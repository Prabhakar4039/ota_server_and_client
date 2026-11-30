# Design note

## 1. Goal

Let a device check for an update, download it, verify it and activate it, so that **no failure
at any point leaves the device broken**. After any run, crashed or not, the device runs either
its old version or the new version, complete and verified, and the server eventually hears
what happened.

Scope (from the assignment): local HTTP server, command-line device client, dummy update files.
"Activation" replaces one application data file in a test folder.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Publisher / server machine
        A[admin CLI<br/>python -m ota.admin] -- signs with --> K[(private key)]
        A -- "(1) copy file" --> B[(artifacts/&lt;sha256&gt;)]
        A -- "(2) POST /releases<br/>admin token" --> S
    end
    subgraph Server
        S[HTTP API<br/>Flask] --> DB[(SQLite<br/>settings, devices,<br/>releases, reports)]
        S --> B
    end
    subgraph Device
        C[client<br/>python -m ota.client] --> ST[(state.json<br/>journal + outbox)]
        C --> APP[(app.data)]
        C -- reads --> ID[(identity.json<br/>id, tenant, model, token)]
        C -- trusts --> P[(signing.pub)]
    end
    C -- "GET /device/next" --> S
    C -- "GET /artifacts/sha" --> S
    C -- "POST /device/status" --> S
```

| Part | Responsibility | Code |
|---|---|---|
| Admin CLI | Create signing keys; store artifacts; register, roll out and revoke releases over the admin API; provision devices | `ota/admin.py` |
| Server | Authenticate devices and the admin; choose releases by tenant, model, version and rollout; serve artifacts; record status reports | `ota/server/` |
| Client | Recover, flush queued reports, check, validate, download, verify, health-check, activate, report | `ota/client/` |
| Shared | Version parsing, Ed25519 signing, hashing, atomic writes, input formats | `ota/*.py` |

**Publishing is two steps.** The admin tool copies the file into the server's content-addressed
artifact store, a local file operation on the server machine. It then registers the release
with `POST /releases` over HTTP, authenticated with the admin token. The API checks that the
stored bytes really match the `sha256` and `size` in the request (422 otherwise) and refuses
duplicates (409). Nothing writes to the database except the server.

## 3. Identity, credentials and ownership

- On first start the server **seeds three devices** across two tenants and two hardware
  models (`device-001` acme/thermo-v1, `device-002` acme/thermo-v2, `device-003`
  globex/thermo-v1) plus one admin token, all in a single transaction.
- Each device gets its **own** 256-bit random token. The plaintext goes into
  `var/credentials/<device>.json`, which stands in for factory provisioning. The database
  stores only `sha256(token)`, so a copy of the database contains no working credential. A
  fast hash is appropriate because the tokens are random, not guessable passwords.
- Every device request carries `Authorization: Bearer <token>`. The server looks the hash up
  and gets the device record (id, tenant, model). That record, not anything in the request,
  decides which releases apply.
- **Ownership.** The `device_id` a request names must be the authenticated device's id, so a
  device cannot check for, download as, or report for another device (403). Admin routes need
  the admin token; a device token there is 401, and the same holds the other way round.
- The request log contains method, path, status and the authenticated device id. It never
  contains headers or bodies. A test asserts that no token ever appears in it.

## 4. Update flow

```mermaid
sequenceDiagram
    participant D as Device client
    participant S as Server
    D->>D: recover(): roll back any interrupted activation
    D->>S: POST /device/status for each queued report (oldest first)
    D->>S: GET /device/next?device_id&current_version  (Bearer token)
    S-->>D: 200 {manifest, signature, download_url}  or  204
    D->>D: validate: signature, tenant+model, newer, size, sha256 format, URL
    D->>D: journal pending = downloading
    D->>S: GET /artifacts/<sha256>  (Range: bytes=N- when resuming)
    S-->>D: bytes (200 or 206)
    D->>D: verify size + sha256 against the signed manifest
    D->>D: HEALTH CHECK the staged candidate (before activation)
    D->>D: journal pending = installing
    D->>D: backup -> atomic swap -> verify active file (rollback on any error)
    D->>D: commit: version = new; queue report in outbox
    D->>S: POST /device/status {report_id, status, stage, installed_version}
```

### What each step guards against

| Step | Check | Failure result |
|---|---|---|
| Check | Bearer token; retries with exponential backoff on connection errors and 5xx | 401/403 → exit 3; unreachable → exit 2; nothing changed |
| Validate | Ed25519 signature over exactly `{hardware_model, sha256, size, tenant, version}` | Exit 1, nothing downloaded |
| Validate | tenant + model equal the device's own (identity.json) | Exit 1 |
| Validate | version strictly newer than installed (downgrade protection) | Exit 1 |
| Validate | size ≤ 100 MiB, download URL is a server-relative path | Exit 1 |
| Precheck | Free disk space ≥ new file + backup | Exit 1 |
| Download | Writes to `staging/<sha256>.part`, never to `app.data` | Old app untouched |
| Download | `Content-Length` must match the signed size; reading stops at the signed size | Exit 1, partial file deleted |
| Download | Dropped connection: retry and continue from the last byte (HTTP Range) | Resumed in this run or the next |
| Verify | Size and SHA-256 equal the signed manifest | Exit 1, file deleted (never resumed) |
| **Health check** | Candidate is valid UTF-8 `key = value`, has `app_name` and `app_version`, and `app_version` equals the release version | Exit 1, **never activated**, file deleted |
| Activate | Backup, then `os.replace` (atomic), then verify the active file's hash | Any error: rollback, exit 1 |

**Why two checks around activation?** The **pre-activation health check** answers "is this a
working build?". A signed, hash-correct release can still be broken, for example the wrong
file was uploaded; `samples/app-1.3.0-broken.txt` is exactly that. Catching it before the swap
means the running app is never touched. The **post-swap verify** answers a different
question, "did the swap itself produce the right file?", and keeps rollback protection for
the activation step.

## 5. Activation and crash safety

```
device/
  app.data          the active application file
  app.data.prev     backup, present only while an activation is in progress
  state.json        {version, previous_version, pending, last_result, outbox}
  identity.json     {device_id, tenant, hardware_model, token}
  signing.pub       the publisher's public key
  staging/          <sha256>.part downloads
  ota.log           client log
```

**Two rules make crashes safe:**

1. **Every write is atomic.** Files are written to `*.tmp`, flushed with `fsync`, then moved into
   place with `os.replace`. A reader sees the old file or the new file, never half of one.
2. **Journal before acting.** `state.json` records `pending.phase = "installing"` (plus whether
   there was a previous file) before the first change to `app.data`. On start-up,
   `Updater.recover()` reads it and rolls back to the last committed version.

```
discard stale app.data.prev         (before journaling, so any .prev seen later is this install's)
journal  pending = installing, had_previous
copy     app.data -> app.data.prev.tmp -> rename -> app.data.prev
rename   staging/<sha>.part -> app.data          <- the switch-over
verify   sha256(app.data) == manifest.sha256
commit   state.json: version = new, pending = None, report queued
delete   app.data.prev
```

| Crash point | On disk afterwards | Next start |
|---|---|---|
| During download | partial `.part`, `pending = downloading` | Resumes from the last byte if the same release is still offered; otherwise deletes it |
| During the health check | complete `.part`, `pending = downloading` | Re-verifies and re-checks the complete file |
| While copying the backup | no `.prev`, `app.data` untouched | No backup means the swap never happened: nothing to restore |
| After the swap, before the commit | `app.data` = new, `.prev` = old, `state.json` says old | Restores `.prev`, back to the old version; the release is offered again and installed cleanly |
| While writing `state.json` | old `state.json` intact (atomic) | Same as the row above |
| After the commit, before deleting `.prev` | stale `.prev` | Harmless: deleted before the next activation journals |

`test_crash_during_activation_is_recovered_on_next_start` kills the client process with
`os._exit` right after the rename, then starts it again.

## 6. Reporting that survives failures

Each finished attempt (success, failed, rolled back, recovery) becomes a report with a random
`report_id`. The report is **appended to `state.json`'s `outbox` in the same atomic write** that
records the result. Only then is it sent.

- At the start of every run, queued reports are sent oldest first. Each one is removed from the
  outbox only after the server answers 201 (stored) or 200 (already had it). On a network
  error, 5xx, 401 or 403 the rest stay queued for the next run.
- The server stores `report_id` as UNIQUE and updates the device's `current_version` and
  `last_status` **in the same transaction**. A resend after a lost response therefore changes
  nothing: the client never double-counts, and the server's view of the device stays correct.
- A report the server calls malformed (400) is dropped with an error log, since resending it
  cannot help. The outbox is capped at 100 entries.
- `test_report_made_while_the_server_is_down_is_delivered_later` covers the real case: a crash,
  a restart while the server is down (recovery report queued), then the server returns and the
  report arrives before the next update proceeds.

## 7. Server-side decisions

**Release targets.** A release belongs to exactly one tenant and one hardware model.
`UNIQUE(tenant, hardware_model, version)` makes versions immutable per target. The same
version number may exist for another model, for example 1.1.0 for thermo-v1 and for
thermo-v2.

**Selection** (`ota/server/selection.py`). A release is offered when all of these hold:

- tenant matches **and** hardware model matches,
- it is not revoked,
- it is strictly newer than the device's version,
- the device falls inside the rollout percentage.

The highest version that passes wins. A device outside the rollout of 1.2.0 still gets 1.1.0.

**Staged rollout.** `bucket = sha256(device_id + ":" + version) mod 100`, and a device is
included when `bucket < rollout`. The rule is deterministic, so nothing is stored per device.
Raising 10% to 50% only adds devices. Including the version means a different slice of the
fleet goes first for each release. The tests check 0%, 25% and 100% separately over 1,000
numeric-style and 1,000 purely alphabetic device ids.

**Content-addressed artifacts.** A file is stored as `artifacts/<sha256>`. A name can never point
at different bytes, and identical files are stored once. A device may download an artifact only
while an active release **for its own tenant and model** points at it.

**Persistence.** Every piece of state is in SQLite: settings, devices, releases and reports.
Each call uses its own short connection (safe with Flask's threaded server), and multi-row
changes are single transactions. `test_everything_survives_a_server_restart` stops a real
server process and starts a new one on the same data directory. Devices (with their reported
versions), releases and reports are identical afterwards, the database is not re-seeded, and
the same credentials still work.

## 8. Security model

| Threat | Defence |
|---|---|
| A stranger calls the API | Every route except `/healthz` needs a token (401) |
| One device impersonates another | Token → device record; the named `device_id` must match (403) |
| A device tries another tenant's or model's firmware | Selection and artifact access use the server's device record; the client also checks the signed tenant/model |
| A device token used for admin actions | Admin routes accept only the admin token (401) |
| Database copied | Only token hashes are stored |
| Credentials leak through logs | The log has method/path/status/device id only; tested |
| Corrupted or tampered artifact | SHA-256 and size inside the **signed** manifest |
| Compromised server publishing its own release | Ed25519 signature; the private key is never on the server or device |
| Replayed old release (downgrade) | Client accepts only strictly newer versions |
| Signed but broken build | Pre-activation health check |
| Endless or oversized response | Size cap, signed size, `Content-Length` check, byte counter |
| Path traversal on `/artifacts/<name>` | Name must be 64 lowercase hex characters before any path is built |
| Duplicate or replayed status report | `report_id` UNIQUE; a repeat changes nothing |

**Not covered:** TLS, token rotation and expiry, and enrolling new devices. See README
section 8.

## 9. Trade-offs

| Choice | Alternative | Why |
|---|---|---|
| Flask + SQLite | FastAPI, Postgres | Minimal setup on any laptop; meets the persistence requirement with no service to install |
| Random bearer tokens, hashed | Passwords, mTLS, JWT | Strong and simple. mTLS is the production upgrade; JWTs add expiry handling not needed here. |
| Server-seeded credentials written to files | Enrolment API | The assignment asks for seeded devices; files stand in for factory provisioning |
| Ed25519 via `cryptography` | GPG, X.509 | Small keys, fast, one well-reviewed library call. Signing logic is ours, primitives are not. |
| Health check on the staged candidate, plus a post-swap verify | Health check after activation only | Broken builds never touch the active app; the post-swap verify still guards the swap |
| Roll back after a crash | Resume the activation | Always safe; the cost is one repeated download |
| Report outbox in `state.json` | Separate queue file or database | One atomic write records the result and its report together, so neither can be lost alone |
| Polling client | Server push | Devices behind NAT cannot be reached; polling is the norm for OTA |
