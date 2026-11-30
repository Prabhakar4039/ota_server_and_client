# OTA update system

A small over-the-air (OTA) update system, built from scratch: an **update server**, an **admin
tool** to publish releases, and a **device client** that checks for an update, downloads it,
verifies it and activates it safely, rolling back on any failure.

"Activation" replaces an application data file (`device/app.data`) inside a test folder. There
is no hardware and there are no external services; everything runs locally.

```
  admin tool ──publish (signed)──▶  SERVER (Flask + SQLite)  ◀──check / download / report──  DEVICE CLIENT
  python -m ota.admin               python -m ota.server                                    python -m ota.client
```

**What it does**

- **Signed releases.** Every release manifest is signed with an Ed25519 key that never leaves the
  publisher. Devices hold only the public key, so a tampered server cannot push its own update.
- **Verified downloads.** Size and SHA-256 are checked against the signed manifest before anything
  is installed.
- **Safe activation.** The client takes a backup, swaps the file in one atomic rename, runs a
  health check, and rolls back automatically if any step fails.
- **Crash-safe.** A journal in `state.json` lets the next start recover from a power cut in the
  middle of an install.
- **Resumable downloads.** Interrupted downloads continue from the last byte (HTTP Range) instead
  of starting again.
- **Fleet control.** Channels (`stable` / `beta`), staged rollout by percentage, and revoking a bad
  release.
- **Downgrade protection.** A device never installs a version that is older than or equal to the
  one it runs.
- **Reporting.** The server records each device's last check-in and the result of every update
  attempt.

---

## 1. Setup (about 2 minutes)

You need **Python 3.10 or newer** and `git` (or the ZIP). Run every command from the project
folder.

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

Expected last line: `129 passed`.

---

## 2. See everything in one command

```
python scripts/demo.py
```

This starts a real server process and walks one device through 12 scenarios: the happy path plus
every failure case. It prints each step and ends with a summary:

```
  PASS  fresh install                exit 0, device on 1.0.0
  PASS  update 1.0.0 -> 1.1.0        exit 0, device on 1.1.0
  PASS  up to date                   exit 0, device on 1.1.0
  PASS  rollout 0% not offered       exit 0, device on 1.1.0
  PASS  rollback on install failure  exit 1, device on 1.1.0
  PASS  crash mid-install            exit 99, device on 1.1.0
  PASS  recovery after crash         exit 0, device on 1.2.0
  PASS  corrupted artifact rejected  exit 1, device on 1.2.0
  PASS  forged signature rejected    exit 1, device on 1.2.0
  PASS  revoked not offered          exit 0, device on 1.2.0
  PASS  download resumed             exit 0, device on 1.5.0
  PASS  server unreachable           exit 2, device on 1.5.0

  12/12 scenarios passed
```

It works in a temporary folder and never touches `./var`, `./keys` or `./device`. It takes about
20 seconds.

---

## 3. Try it by hand

Use **two terminals**, both in the project folder with the virtual environment activated.

### 3.1 Happy path

**Terminal 1: keys, first release, server**

```
python -m ota.admin keygen
python -m ota.admin publish 1.0.0 samples/app-1.0.0.txt --notes "first release"
python -m ota.server
```

The server listens on `http://127.0.0.1:8000`. Leave it running.

**Terminal 2: the device**

```
python -m ota.client update
python -m ota.client status
```

```
INFO    device device-001 runs 0.0.0 on 'stable'; checking for updates
INFO    update available: 0.0.0 -> 1.0.0 (90 bytes)
INFO    verified size and sha256
INFO    installing 1.0.0
INFO    updated 0.0.0 -> 1.0.0
```

Publish a new version and update again:

```
python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --notes "night mode"
python -m ota.client update          # updated 1.0.0 -> 1.1.0
python -m ota.client update          # already up to date
```

The installed file is `device/app.data`. The device's state is `device/state.json`. Its log is
`device/ota.log`.

### 3.2 Failure cases

Failures are triggered on purpose with the `OTA_FAULT` environment variable (see
[ota/client/faults.py](ota/client/faults.py)). Set it like this:

| Shell | Set | Clear |
|---|---|---|
| PowerShell | `$env:OTA_FAULT = "after-swap"` | `Remove-Item Env:OTA_FAULT` |
| bash / zsh | `export OTA_FAULT=after-swap` | `unset OTA_FAULT` |

First publish something to update to: `python -m ota.admin publish 1.2.0 samples/app-1.2.0.txt`

| Scenario | How to trigger | Expected result |
|---|---|---|
| Install fails after the swap | `OTA_FAULT=after-swap`, then `python -m ota.client update` | exit 1, `rolled back: previous app.data restored`, still on 1.1.0 |
| Health check fails | `OTA_FAULT=health-check`, then update | exit 1, rolled back, still on 1.1.0 |
| Power loss mid-install | `OTA_FAULT=crash-after-swap`, then update | process dies with exit 99. Clear `OTA_FAULT` and run `update` again: `previous install of 1.2.0 was interrupted; rolling back`, then a clean install of 1.2.0 |
| Connection drops mid-download | `OTA_FAULT=download-interrupt`, then update | `resuming download at byte 65536` (needs a file over 64 KB, as the demo uses) |
| Server down | stop the server (Ctrl+C), then update | exit 2, `cannot reach update server`, nothing changed |
| Corrupted artifact | publish a release, then edit its file in `var/blobs/` | exit 1, `sha256 mismatch`, nothing changed |
| Forged release | `python -m ota.admin keygen --out-dir var/evil`, then `python -m ota.admin publish 1.3.0 samples/app-1.2.0.txt --key var/evil/signing.key` | exit 1, `manifest signature is invalid`, nothing changed |
| Staged rollout | `publish ... --rollout 0`, then later `python -m ota.admin rollout <version> 100` | not offered until the rollout is raised |
| Bad release | `python -m ota.admin revoke <version>` | no longer offered or downloadable |

See what every device reported:

```
python -m ota.admin reports
python -m ota.admin devices
python -m ota.admin releases
```

To start over, stop the server and delete `var/`, `device/` and `keys/`.

---

## 4. Tests

```
python -m pytest                 # 129 tests, about 20 seconds
python -m pytest --cov           # with coverage (93%)
ruff check .                     # lint
ruff format --check .            # formatting
```

| File | What it covers |
|---|---|
| `tests/test_end_to_end.py` | Real server over HTTP and a real device folder: happy path, rollout, revoke, server down, corrupted, truncated and oversized artifacts, forged signature, rollback at three fault points, crash and recovery in a real subprocess, download resume within a run and across runs |
| `tests/test_download.py` | The downloader against a deliberately broken server: endless stream, Range ignored, wrong Content-Range, 404, non-JSON response |
| `tests/test_offer_validation.py` | Client checks before downloading: downgrade, channel, size, sha256, extra fields, absolute URLs, tampered or missing signature |
| `tests/test_server_api.py` | Every endpoint, input validation, Range support, path traversal, JSON errors |
| `tests/test_selection.py` | Which release a device is offered: newest, channel, revoked, rollout buckets |
| `tests/test_admin.py` | Admin CLI: keygen, publish validation, immutable versions, rollout, revoke |
| `tests/test_signing.py`, `tests/test_versions.py` | Signatures and version parsing |

Results from the last run are in [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md).

---

## 5. Command reference

**Server:** `python -m ota.server [--host 127.0.0.1] [--port 8000] [--data-dir var]`

**Admin** (runs on the server machine; works directly on `--data-dir`):

| Command | Purpose |
|---|---|
| `keygen [--out-dir keys] [--force]` | Create the signing key pair |
| `publish VERSION FILE [--channel stable] [--rollout 100] [--notes ...] [--key keys/signing.key]` | Sign and publish a release |
| `releases [--channel C]` | List releases |
| `rollout VERSION PERCENT` | Change the staged-rollout percentage |
| `revoke VERSION` | Stop offering a release |
| `devices` / `reports [--device ID]` | Fleet check-ins and update results |

**Client:** `python -m ota.client [update|status]`, with these options:

| Option | Default |
|---|---|
| `--server` | `http://127.0.0.1:8000` or `$OTA_SERVER` |
| `--device-id` | `device-001` or `$OTA_DEVICE_ID` |
| `--device-dir` | `device` |
| `--channel` | `stable` |
| `--public-key` | `keys/signing.pub` |
| `--retries` / `--backoff` / `--timeout` | `3` / `0.5` s / `10` s |
| `-v` | debug logging |

**Client exit codes**

| Code | Meaning |
|---|---|
| `0` | Updated, or already up to date |
| `1` | Update failed or was rolled back. The device still runs a complete, verified version. |
| `2` | Server unreachable. Nothing changed. |
| `3` | Local problem: missing public key or unreadable state file |
| `99` | Only with `OTA_FAULT=crash-...`: simulated power loss |

---

## 6. Project layout

```
ota/
  versions.py, signing.py, fileutil.py, validation.py   shared by server and client
  admin.py                 admin CLI: keygen, publish, rollout, revoke, reports
  server/
    app.py                 HTTP API (Flask)
    store.py               SQLite: releases, devices, reports
    selection.py           which release a device gets (channel, rollout, revoke)
  client/
    cli.py                 command line, logging, exit codes
    updater.py             the update flow and recovery
    api.py                 HTTP: check with retry, resumable download, reports
    installer.py           backup, atomic swap, health check, rollback
    state.py               state.json journal
    faults.py              fault injection for tests and demos
    errors.py              error types, each tagged with its stage
samples/                   dummy update files (app-1.0.0.txt, 1.1.0, 1.2.0)
scripts/demo.py            runs every scenario end to end
tests/                     pytest suite
docs/                      design note, API, test results, debugging log
```

Created when you run it (git-ignored): `var/` (server database and artifacts), `keys/` (signing
keys), `device/` (the simulated device).

---

## 7. Documents

- [docs/DESIGN.md](docs/DESIGN.md): design note covering architecture, update flow, crash
  safety, security model, and decisions and trade-offs
- [docs/API.md](docs/API.md): HTTP API reference with examples
- [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md): test, coverage, lint and demo output
- [docs/DEBUG_LOG.md](docs/DEBUG_LOG.md): every real failure hit while building, and how it
  was fixed

---

## 8. Unfinished work and next steps

Everything the assignment asks for is implemented and tested. These are the known gaps,
roughly in priority order, each with the next step to close it.

| Gap | Why it matters | Next step |
|---|---|---|
| Reports are best-effort | If the server goes down between the install and the report, that report is lost. The device itself is fine. | Keep unsent reports in an `outbox` list in `state.json` and send them on the next successful check |
| Health check is a hash check | It proves the right bytes are in place, not that the app runs | Make the health check a hook: start the app and wait for a heartbeat before committing |
| No directory `fsync` | On Linux, a rename is only guaranteed to survive power loss after the folder is fsynced | `os.fsync` the device folder after each `os.replace` (POSIX only) |
| Plain HTTP on localhost | Signatures protect integrity, but traffic is readable | Put the server behind HTTPS (for example nginx with TLS) |
| Flask development server | Not built for production load | Run `create_app()` under `waitress` or `gunicorn` |
| Single signing key | A leaked key cannot be rotated without touching every device | Let devices trust a small set of keys, and sign key rotations with the old key |
| Devices are not authenticated | Any client can check in as any `device_id` | Give each device a token or client certificate |
| Tested locally on Windows 11 only | macOS and Linux behaviour is expected but not yet observed | `.github/workflows/ci.yml` runs lint, tests and the demo on Windows, macOS and Linux with Python 3.10 and 3.13 after the first push. It has not run yet. |
