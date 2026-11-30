# OTA update system

A small over-the-air (OTA) update system, built from scratch: an **update server**, an **admin
tool** to publish releases, and a **device client** that checks for an update, downloads it,
verifies it, health-checks it and activates it safely, rolling back on any failure.

"Activation" replaces an application data file (`device/app.data`) inside a test folder. There
is no hardware and there are no external services; everything runs locally.

```
 admin tool ──(1) store file locally──▶ var/artifacts/<sha256>
            ──(2) POST /releases ─────▶  SERVER (Flask + SQLite)  ◀── GET /device/next ──────  DEVICE CLIENT
                 admin token                                       ◀── GET /artifacts/<sha> ──   own device token
                                                                   ◀── POST /device/status ──
```

**What it does**

- **Per-device credentials.** The server seeds 3 devices (2 tenants, 2 hardware models). Each
  one has its own secret token; the server stores only its SHA-256. Every device request must
  carry it, and the token must belong to the device ID in the request: no or wrong token is
  **401**, someone else's device ID is **403**.
- **Tenant and hardware-model matching.** Releases target one tenant and one model. A device
  is only offered, and can only download, releases for its own tenant and model.
- **Admin API.** `POST /releases`, `GET /releases`, `PATCH /releases/<id>`, `GET /devices` and
  `GET /reports`, all requiring the admin token. Duplicate releases are refused with **409**.
- **Signed releases.** Every manifest is signed with an Ed25519 key that never leaves the
  publisher. Devices verify it, so a tampered server cannot push its own update.
- **Verified downloads.** Size and SHA-256 are checked against the signed manifest.
- **Health check before activation.** The staged candidate is checked before it touches the
  active app. A broken build is never activated.
- **Safe activation.** The client takes a backup, swaps the file in one atomic rename,
  verifies it, and rolls back automatically if anything fails.
- **Crash-safe.** A journal in `state.json` lets the next start recover from a power cut in the
  middle of an activation.
- **Report retry.** A status report that cannot be delivered is kept in `state.json` and sent
  again on the next run. Each report has an ID, so a resend is never counted twice.
- **Resumable downloads.** Interrupted downloads continue from the last byte (HTTP Range).
- **Staged rollout and revoke.** Deterministic percentage rollout, plus revoking bad releases.
- **Downgrade protection.** A device never installs a version that is older than or equal to
  the one it runs.

How this maps to each assignment requirement: [docs/COMPLIANCE.md](docs/COMPLIANCE.md).

---

## 1. Setup (about 2 minutes)

You need **Python 3.10 or newer**. Run every command from the project folder.

**Windows (PowerShell)**

```powershell
cd ota-system
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

> If PowerShell refuses to run `Activate.ps1`, run
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first. That setting only lasts
> for the current window.

**macOS / Linux**

```bash
cd ota-system
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Check the setup worked:

```
python -m pytest -q
```

Expected last line: `240 passed` (includes three added regression tests).

---

## 2. See everything in one command

```
python scripts/demo.py
```

This starts a real server process, provisions the seeded devices and walks them through 19
scenarios, the happy path plus every failure case. It ends with a summary:

```
  PASS  fresh install                   exit 0, device-001 on 1.0.0
  PASS  update 1.0.0 -> 1.1.0           exit 0, device-001 on 1.1.0
  PASS  up to date (204)                exit 0, device-001 on 1.1.0
  PASS  acme/thermo-v2 not offered      exit 0, device-002 on 0.0.0
  PASS  globex/thermo-v1 not offered    exit 0, device-003 on 0.0.0
  PASS  other device's token refused    exit 3, device-001 on 1.1.0
  PASS  rollout 0% not offered          exit 0, device-001 on 1.1.0
  PASS  rollback on activation failure  exit 1, device-001 on 1.1.0
  PASS  crash mid-activation            exit 99, device-001 on 1.1.0
  PASS  recovery after crash            exit 0, device-001 on 1.2.0
  PASS  broken build never activated    exit 1, device-001 on 1.2.0
  PASS  corrupted artifact rejected     exit 1, device-001 on 1.2.0
  PASS  forged signature rejected       exit 1, device-001 on 1.2.0
  PASS  revoked not offered             exit 0, device-001 on 1.2.0
  PASS  download resumed                exit 0, device-001 on 1.6.0
  PASS  report queued                   exit 0, device-001 on 1.7.0; 1 queued
  PASS  queued report delivered         exit 0, device-001 on 1.7.0; 0 queued
  PASS  server unreachable              exit 2, device-001 on 1.7.0
  PASS  state survives restart          exit 0, device-001 on 1.7.0; server still records device-001 on 1.7.0

  19/19 scenarios passed
```

It works in a temporary folder and never touches `./var`, `./keys` or `./device`. It takes about
20 seconds.

---

## 3. Try it by hand

Use **two terminals**, both in the project folder with the virtual environment activated.

### 3.1 Happy path

**Terminal 1: the server**

```
python -m ota.server
```

On its first start the server creates `var/ota.db`, seeds three devices and writes their
credentials, plus the admin token, to `var/credentials/`:

```
INFO    ota.server: new database: seeded 3 devices and an admin token; credentials written to ...\var\credentials
INFO    ota.server: listening on http://127.0.0.1:8000
```

| Seeded device | Tenant | Hardware model |
|---|---|---|
| `device-001` | `acme` | `thermo-v1` |
| `device-002` | `acme` | `thermo-v2` |
| `device-003` | `globex` | `thermo-v1` |

**Terminal 2: publisher and device**

```
python -m ota.admin keygen
python -m ota.admin publish 1.0.0 samples/app-1.0.0.txt --tenant acme --model thermo-v1 --notes "first release"
python -m ota.admin provision device-001 device
python -m ota.client update
python -m ota.client status
```

`publish` first copies the file into the artifact store (`var/artifacts/<sha256>`), then
registers it with `POST /releases` using the admin token from `var/credentials/admin.token`.
`provision` loads `device-001`'s identity and token plus the public key into `device/`.

```
INFO    device device-001 (acme/thermo-v1) runs 0.0.0; checking for updates
INFO    update available: 0.0.0 -> 1.0.0 (90 bytes)
INFO    verified size and sha256
INFO    candidate passed its health check
INFO    activating 1.0.0
INFO    updated 0.0.0 -> 1.0.0
INFO    delivered 1 status report(s) to the server
```

Publish a new version and update again:

```
python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --tenant acme --model thermo-v1
python -m ota.client update          # updated 1.0.0 -> 1.1.0
python -m ota.client update          # already up to date (server answered 204)
python -m ota.admin devices          # device-001 is on 1.1.0, last status success
```

The device folder holds `app.data` (the installed app), `state.json` (version, journal and
unsent reports), `identity.json`, `signing.pub` and `ota.log`.

### 3.2 Failure cases

Failures are triggered on purpose with the `OTA_FAULT` environment variable (see
[ota/client/faults.py](ota/client/faults.py)):

| Shell | Set | Clear |
|---|---|---|
| PowerShell | `$env:OTA_FAULT = "after-swap"` | `Remove-Item Env:OTA_FAULT` |
| bash / zsh | `export OTA_FAULT=after-swap` | `unset OTA_FAULT` |

First publish something to update to:
`python -m ota.admin publish 1.2.0 samples/app-1.2.0.txt --tenant acme --model thermo-v1`

| Scenario | How to trigger | Expected result |
|---|---|---|
| Broken build | `python -m ota.admin publish 1.3.0 samples/app-1.3.0-broken.txt --tenant acme --model thermo-v1`, then `update` | exit 1, `update failed at stage 'health'`, the app is never touched. Revoke it afterwards (row below). |
| Activation fails after the swap | `OTA_FAULT=after-swap`, then `update` | exit 1, `rolled back: previous app.data restored` |
| Power loss mid-activation | `OTA_FAULT=crash-after-swap`, then `update` | process dies with exit 99. Clear `OTA_FAULT` and `update` again: rolls back, then installs cleanly |
| Report cannot be sent | `OTA_FAULT=report-send`, then `update` | update succeeds, `1 status report(s) kept for the next run`; the next `update` delivers it |
| Connection drops mid-download | `OTA_FAULT=download-interrupt`, then `update` | `resuming download at byte 65536` (needs a file over 64 KB, as the demo uses) |
| Wrong tenant / model | `python -m ota.admin provision device-003 device-003`, then `python -m ota.client update --device-dir device-003` | `already up to date`: acme/thermo-v1 releases are not offered to globex |
| Wrong credential | edit the `token` in `device/identity.json`, then `update` | exit 3, `server rejected this device's token (HTTP 401)` |
| Server down | stop the server (Ctrl+C), then `update` | exit 2, `cannot reach update server`, nothing changed |
| Server restart | start the server again, then `python -m ota.admin devices` | every device still shows the version it reported |
| Corrupted artifact | publish, then edit the file in `var/artifacts/` | exit 1, `sha256 mismatch` |
| Forged release | `python -m ota.admin keygen --out-dir var/evil`, then `publish 1.4.0 samples/app-1.2.0.txt --tenant acme --model thermo-v1 --key var/evil/signing.key` | exit 1, `manifest signature is invalid` |
| Staged rollout | `publish ... --rollout 0`, later `python -m ota.admin rollout <version> 100 --tenant acme --model thermo-v1` | not offered until the rollout is raised |
| Bad release | `python -m ota.admin revoke <version> --tenant acme --model thermo-v1` | no longer offered or downloadable |

See what the devices reported: `python -m ota.admin reports`.

To start over, stop the server and delete `var/`, `device*/` and `keys/`.

---

## 4. Tests

```
python -m pytest                 # 240 tests expected; timing depends on machine
python -m pytest --cov           # with coverage
ruff check .                     # lint
ruff format --check .            # formatting
```

| File | What it covers |
|---|---|
| `tests/test_end_to_end.py` | Real server over HTTP, real device folders, real admin CLI: happy path, tenant/model matching for all 3 devices, rollout, revoke, server down, corrupted/truncated/oversized artifacts, forged signature, wrong and stolen tokens, broken build stopped before activation, rollback at two fault points, crash and recovery in a real subprocess, report retry (fault and real outage), download resume |
| `tests/test_persistence.py` | Real server **process** restart checks: persisted devices/releases/reports and identical rollout membership for 2,000 numeric-style and alphabetic IDs across restart |
| `tests/test_server_api.py` | Every endpoint: seeding, auth and ownership, release validation, update selection, artifact access, malformed-then-valid recovery, safe structured error logging, generic unexpected-error handling, and no credential/request-body leakage |
| `tests/test_selection.py` | Release choice: tenant × model, revoked, newest; rollout at 0 %, 25 % and 100 % over 2,000 IDs (1,000 numeric-style, 1,000 alphabetic) |
| `tests/test_health.py` | The pre-activation health check |
| `tests/test_offer_validation.py` | Client checks before downloading: downgrade, tenant/model, size, sha256, extra fields, URLs, signature |
| `tests/test_download.py` | Downloader and update check against a deliberately broken server |
| `tests/test_admin.py` | Admin CLI: keygen, publish (store + `POST /releases`), validation, wrong/missing admin token, rollout, revoke, provision |
| `tests/test_signing.py`, `tests/test_versions.py` | Signatures and version parsing |

Results from the last run are in [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md).

---

## 5. Command reference

**Server:** `python -m ota.server [--host 127.0.0.1] [--port 8000] [--data-dir var]`

**Admin.** Global options: `--server` (default `http://127.0.0.1:8000`), `--data-dir`
(default `var`), `--admin-token` (default: `$OTA_ADMIN_TOKEN`, else
`<data-dir>/credentials/admin.token`).

| Command | Purpose | Talks to |
|---|---|---|
| `keygen [--out-dir keys] [--force]` | Create the signing key pair | local |
| `publish VERSION FILE --tenant T --model M [--rollout 100] [--notes ...] [--key keys/signing.key]` | Store the file, sign, `POST /releases` | local + HTTP |
| `releases [--tenant T] [--model M]` | List releases | HTTP |
| `rollout VERSION PERCENT --tenant T --model M` | Change the staged-rollout percentage | HTTP |
| `revoke VERSION --tenant T --model M` | Stop offering a release | HTTP |
| `devices` | Devices with tenant, model and reported version | HTTP |
| `reports [--device ID]` | Update results reported by devices | HTTP |
| `provision DEVICE_ID DEVICE_DIR [--public-key keys/signing.pub]` | Load a seeded device's identity + public key | local |

**Client:** `python -m ota.client [update|status]`

| Option | Default |
|---|---|
| `--server` | `http://127.0.0.1:8000` or `$OTA_SERVER` |
| `--device-dir` | `device` |
| `--identity` | `<device-dir>/identity.json` |
| `--public-key` | `<device-dir>/signing.pub` |
| `--retries` / `--backoff` / `--timeout` | `3` / `0.5` s / `10` s |
| `-v` | debug logging |

**Client exit codes**

| Code | Meaning |
|---|---|
| `0` | Updated, or already up to date |
| `1` | Update failed or was rolled back. The device still runs a complete, verified version. |
| `2` | Server unreachable. Nothing changed. |
| `3` | Local or credential problem: missing identity or public key, unreadable state file, or the server rejected the token (401) or ownership (403) |
| `99` | Only with `OTA_FAULT=crash-...`: simulated power loss |

---

## 6. Project layout

```
ota/
  versions.py, signing.py, fileutil.py, validation.py   shared by server, admin and client
  admin.py                 admin CLI (HTTP client for the admin API, plus keygen/provision)
  server/
    app.py                 HTTP API (Flask): auth, ownership, validation, request log
    store.py               SQLite: settings, devices, releases, reports
    seed.py                first-start seeding: 3 devices + admin token
    auth.py                bearer tokens (only hashes are stored)
    selection.py           which release a device gets (tenant, model, rollout, revoke)
  client/
    cli.py                 command line, logging, exit codes
    updater.py             the update flow, recovery and report queue
    api.py                 HTTP: authenticated check with retry, resumable download, reports
    health.py              pre-activation health check of the candidate
    installer.py           backup, atomic swap, post-swap verify, rollback
    identity.py            identity.json (device id, tenant, model, token)
    state.py               state.json: journal + outbox
    faults.py              fault injection for tests and demos
    errors.py              error types, each tagged with its stage
samples/                   dummy update files, including a deliberately broken build
scripts/demo.py            runs every scenario end to end
tests/                     pytest suite
docs/                      design note, API, compliance, test results, debugging log
```

Created when you run it (git-ignored): `var/` (database, artifacts and **credentials**),
`keys/` (signing keys), `device*/` (simulated devices).

---

## 7. Documents

- [docs/DESIGN.md](docs/DESIGN.md): architecture, update flow, crash safety, security model,
  decisions and trade-offs
- [docs/API.md](docs/API.md): HTTP API reference with every status code
- [docs/COMPLIANCE.md](docs/COMPLIANCE.md): each assignment requirement, how it is met, and the
  test that proves it
- [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md): test, coverage, lint and demo output
- [docs/DEBUG_LOG.md](docs/DEBUG_LOG.md): every real failure hit while building, and its fix

---

## Submission note: source-control history

The project archive supplied for this review did not contain a `.git` directory, so its earlier
commit history cannot be reconstructed or represented as verified. If the evaluator expects
incremental Git commits (the assignment asks you to commit small changes as you work), submit
the actual repository URL or a repository export that includes its genuine `.git` history. Do not
create backdated or fabricated commits to imply that earlier work was committed incrementally.

## 8. Known limitations and next steps

| Gap | Why it matters | Next step |
|---|---|---|
| Plain HTTP on localhost | Tokens and traffic are readable on the network | Put the server behind HTTPS (for example nginx with TLS) |
| Tokens are long-lived | A leaked device token works until it is replaced | Add token rotation (`POST /devices/<id>/token`) and expiry |
| Only seeded devices | New devices cannot be enrolled through the API | An admin endpoint to register a device and return its token once |
| Health check is simulated | It validates the file, it does not run the app | Boot the candidate in a sandbox or spare A/B slot and wait for a heartbeat |
| No directory `fsync` | On Linux a rename is only guaranteed to survive power loss after the folder is fsynced | `os.fsync` the device folder after each `os.replace` (POSIX only) |
| Flask development server | Not built for production load | Run `create_app()` under `waitress` or `gunicorn` |
| Single signing key | A leaked key cannot be rotated without touching every device | Let devices trust a small set of keys; sign rotations with the old key |
| Tested locally on Windows 11 only | macOS and Linux behaviour is expected but not yet observed | `.github/workflows/ci.yml` runs lint, tests and the demo on Windows, macOS and Linux with Python 3.10 and 3.13 after the first push |
