# Design note

## 1. Goal

Let a device check for an update, download it, verify it and activate it, so that **no failure
at any point leaves the device broken**. After any run, crashed or not, the device runs either
its old version or the new version, complete and verified. Never a mix.

Scope (from the assignment): local HTTP server, command-line device client, dummy update files.
"Activation" replaces one application data file in a test folder.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Publisher machine
        A[admin CLI<br/>python -m ota.admin] -- signs with --> K[(private key)]
    end
    subgraph Server
        S[HTTP API<br/>Flask] --> DB[(SQLite<br/>releases, devices, reports)]
        S --> B[(blobs/&lt;sha256&gt;<br/>artifacts)]
    end
    subgraph Device
        C[client<br/>python -m ota.client] --> ST[(state.json<br/>journal)]
        C --> APP[(app.data)]
        C -- trusts --> P[(public key)]
    end
    A -- writes --> DB
    A -- writes --> B
    C -- GET /v1/updates --> S
    C -- GET /v1/artifacts/sha --> S
    C -- POST /v1/reports --> S
```

| Part | Responsibility | Code |
|---|---|---|
| Admin CLI | Create keys; hash, sign and store releases; rollout and revoke | `ota/admin.py` |
| Server | Answer update checks, serve artifacts, record reports. It has **no** endpoint that changes releases. | `ota/server/` |
| Client | Recover, check, validate, download, verify, install, report | `ota/client/` |
| Shared | Version parsing, Ed25519 signing, hashing, atomic file writes | `ota/*.py` |

Releases are published with a local CLI rather than an HTTP admin API on purpose. It removes the
whole "who is allowed to publish" attack surface from the server. The signing key lives only
with the publisher.

## 3. Update flow

```mermaid
sequenceDiagram
    participant D as Device client
    participant S as Server
    D->>D: recover(): finish any interrupted install (roll back)
    D->>S: GET /v1/updates?device_id&current_version&channel
    S-->>D: {update_available, manifest, signature, download_url}
    D->>D: validate: signature, channel, newer than current, size, sha256 format
    D->>D: journal pending = downloading
    D->>S: GET /v1/artifacts/<sha256> (Range: bytes=N- when resuming)
    S-->>D: bytes (200 or 206)
    D->>D: verify size + sha256 against the signed manifest
    D->>D: journal pending = installing
    D->>D: backup -> atomic swap -> health check (rollback on any error)
    D->>D: commit: version = new, pending = none
    D->>S: POST /v1/reports {success | failed | rolled_back, stage, error}
```

### What each step guards against

| Step | Check | Failure result |
|---|---|---|
| Check | Retries with exponential backoff (0.5 s, 1 s, ...) on connection errors and 5xx | Exit 2, nothing changed |
| Validate | Ed25519 signature over exactly `{channel, sha256, size, version}` | Exit 1, nothing downloaded |
| Validate | `version` strictly newer than installed (downgrade protection) | Exit 1 |
| Validate | Channel matches, size ≤ 100 MiB, download URL is a server-relative path | Exit 1 |
| Precheck | Free disk space ≥ new file + backup | Exit 1 |
| Download | Writes to `staging/<sha256>.part`, never to `app.data` | Old app untouched |
| Download | `Content-Length` must match the signed size; reading stops at the signed size | Exit 1, partial file deleted |
| Download | Dropped connection: retry and continue from the last byte (HTTP Range) | Resumed in this run or the next |
| Verify | Size and SHA-256 must equal the signed manifest | Exit 1, file deleted (a corrupt file is never resumed) |
| Install | Backup, then `os.replace` (atomic), then health check | Any error: rollback, exit 1 |

## 4. Activation and crash safety

The device folder:

```
device/
  app.data          the active application file
  app.data.prev     backup, present only while an install is in progress
  state.json        {version, previous_version, pending, last_result}
  staging/          <sha256>.part downloads
  ota.log           client log
```

**Two rules make crashes safe:**

1. **Every write is atomic.** Files are written to `*.tmp`, flushed with `fsync`, then moved into
   place with `os.replace`. A reader sees the old file or the new file, never half of one. This
   applies to `app.data`, `app.data.prev` and `state.json`.
2. **Journal before acting.** `state.json` records `pending.phase = "installing"` (plus whether
   there was a previous file) *before* the first change to `app.data`. On start-up,
   `Updater.recover()` reads it and rolls back to the last known-good version.

The install sequence:

```
discard stale app.data.prev         (before journaling, so any .prev seen later is this install's)
journal  pending = installing, had_previous
copy     app.data -> app.data.prev.tmp -> rename -> app.data.prev
rename   staging/<sha>.part -> app.data          <- the switch-over
check    sha256(app.data) == manifest.sha256
commit   state.json: version = new, pending = None
delete   app.data.prev
```

**If the power is cut at each point:**

| Crash point | On disk afterwards | Next start |
|---|---|---|
| During download | partial `.part`, `pending = downloading` | Resumes from the last byte if the same release is still offered; otherwise deletes it |
| After the download, before journaling the install | complete `.part` | `download()` sees a complete file and skips straight to verify and install |
| While copying the backup | no `.prev` (only `.prev.tmp`), `app.data` untouched | No backup means the swap never happened, so nothing to restore |
| After the backup, before the swap | `.prev` identical to `app.data` | Restores `.prev` (a no-op) |
| After the swap, before the commit | `app.data` = new, `.prev` = old, `state.json` says old | Restores `.prev`, so back to the old version. The release is then offered again and installed cleanly. |
| While writing `state.json` | old `state.json` intact (atomic) | Same as the row above |
| After the commit, before deleting `.prev` | stale `.prev` | Harmless: deleted before the next install journals |

The "after the swap" row is tested for real. `test_crash_during_install_is_recovered_on_next_start`
kills the client process with `os._exit` right after the rename, then starts it again.

**Why roll back rather than "finish" the interrupted install?** After a crash the client cannot
know whether the new version ever passed its health check. Going back to the version that was
last committed is always safe. The cost is one repeated download of a small file.

## 5. Security model

| Threat | Defence |
|---|---|
| Corrupted download (network, disk) | SHA-256 and size checked against the manifest |
| Tampered artifact on the server | Same. The hash is inside the **signed** manifest, so changing both file and hash breaks the signature. |
| Compromised server or database serving its own release | Ed25519 signature. The private key is never on the server or the device. |
| Replaying an old, validly signed release (downgrade) | The client only accepts versions strictly newer than the one installed |
| Beta build pushed to stable devices | `channel` is a signed field and must match the device's channel |
| Endless or oversized response filling the disk | Size cap (100 MiB), signed size, `Content-Length` check, and the byte counter stops at the signed size |
| Path traversal on `/v1/artifacts/<name>` | Name must be 64 lowercase hex characters before any path is built; content-addressed storage |
| Malformed requests | Strict input validation; every error is JSON (`{"error", "message"}`), never a stack trace |

**Not covered:** traffic confidentiality (no TLS), device authentication, and key rotation. See
the README, section 8.

## 6. Server-side decisions

**Content-addressed artifacts.** A file is stored as `blobs/<sha256>`. A name can never point at
different bytes, identical files are stored once, and the URL itself says what the client
should receive. The admin tool copies the file first and hashes **the copy**, so the signed hash
is exactly what is stored, even if the source file changes during publishing.

**Immutable versions.** Publishing an existing version is refused. A fix ships as a new version
and the bad one is revoked. This keeps "version X" meaning the same bytes for every device.

**Selection** (`ota/server/selection.py`). A release is offered when all of these hold:

- the channel matches,
- it is not revoked,
- it is strictly newer than the device's version,
- the device falls inside the rollout percentage.

The highest version that passes wins. A device outside the rollout of 1.2.0 still gets 1.1.0.

**Staged rollout.** `bucket = sha256(device_id + ":" + version) mod 100`, and a device is
included when `bucket < rollout`. The rule is deterministic, so no state is stored per device.
Raising 10% to 50% only adds devices and never drops one. Including the version means a
different slice of the fleet goes first for each release. The tests check that 25% lands
between 20% and 30% over 2,000 devices.

**SQLite.** There are three tables (`releases`, `devices`, `reports`), and each call uses its
own short connection, so it is safe with Flask's threaded server. Writes either commit fully or
roll back. Schema version is in `PRAGMA user_version`.

## 7. Client-side decisions

- **Errors carry their stage** (`check`, `download`, `verify`, `install`, `recovery`), so a
  report says where an update failed, not only that it failed.
- **Resumable vs non-resumable download errors.** A dropped connection keeps the `.part` file
  for next time. A wrong size, wrong range, HTTP 4xx or hash mismatch deletes it, because
  retrying the same bytes cannot help (see DEBUG_LOG entry 2).
- **Fault injection** (`OTA_FAULT`) is built in, so every failure path can be triggered on
  purpose from tests and from the command line. Each fault fires once per process, so a retry
  in the same run can succeed (that is how the resume test works). When the variable is unset,
  each check is a single dictionary lookup.
- **Logging.** Logs go to the console and to `device/ota.log`. Exit codes are stable and
  documented, so scripts and tests can rely on them.

## 8. Trade-offs

| Choice | Alternative | Why |
|---|---|---|
| Flask + SQLite | FastAPI, Postgres | Minimal setup on any laptop; SQLite meets the assignment's persistence requirement with no service to install |
| Ed25519 via `cryptography` | GPG, X.509 | Small keys, fast, one well-reviewed library call. Signing logic is ours, primitives are not. |
| Single-file "app" with backup + rename | A/B partitions | Matches the assignment's "replace an application data file". A/B slots are the hardware equivalent of the same idea. |
| Roll back after a crash | Resume the install | Always safe; it costs one repeat download (section 4) |
| CLI-only admin | HTTP admin API with auth | No publish surface on the server at all |
| Polling client (run `update` on a schedule) | Server push | Devices behind NAT cannot be reached; polling is the norm for OTA |
