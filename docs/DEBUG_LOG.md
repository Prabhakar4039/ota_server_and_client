# Debugging log

Every real failure hit while building the system, written down before the fix: the exact
command, what happened, what was checked, the cause, the fix, and how the fix was confirmed.
All runs were on Windows 11, Python 3.13.1, from the repository root.

Entries 1–3 come from the first version. Its endpoints were `/v1/updates`, `/v1/artifacts/...`
and `/v1/reports`; the output below is copied as it was printed then. Entries from 4 onwards
come from the revision that added device credentials, tenant/model matching, the
`/releases`, `/device/next` and `/device/status` API, the pre-activation health check and the
report retry queue.

---

## 1. Every artifact download returned HTTP 500

**Command**

```powershell
python -m ota.admin keygen
python -m ota.admin publish 1.0.0 samples/app-1.0.0.txt --notes "first release"
python -m ota.server --port 8000        # second terminal
python -m ota.client update
```

**What happened (client)**

```
INFO    update available: 0.0.0 -> 1.0.0 (90 bytes)
WARNING download interrupted (HTTP 500); retry 1/2 in 0.5s
WARNING download interrupted (HTTP 500); retry 2/2 in 1.0s
ERROR   update failed at stage 'download': download incomplete after 3 attempt(s): HTTP 500
exit=1
```

The device itself was fine: `python -m ota.client status` still showed version `0.0.0`, no
`app.data`, and `pending.phase = "downloading"`, so the failure handling did its job. The bug
was on the server.

**What happened (server log)**

```
ERROR   ota.server.app: Exception on /v1/artifacts/eaa9fca93d6c...f251 [GET]
  File "...\ota\server\app.py", line 98, in download_artifact
  File "...\flask\helpers.py", line 518, in send_file
FileNotFoundError: [WinError 3] The system cannot find the path specified:
  '...\ota-system\ota\server\var\blobs\eaa9fca93d6c...f251'
```

**What was checked**

- The file exists at `ota-system\var\blobs\eaa9fca93d6c...` (the admin tool wrote it there).
- The server's `path.is_file()` check passed, otherwise it would have returned 404, not 500.
- But the path in the error is `ota-system\ota\server\var\...`: the `ota\server` part is wrong.

**Cause**

`--data-dir` defaults to the relative path `var`. Python's `Path.is_file()` resolves a relative
path against the current working directory (the repo root), which is correct. Flask's
`send_file()` resolves a relative path against the application's `root_path`, which is the
package folder `ota\server`. The two checks looked at two different folders.

**Fix**

`create_app()` turns the data directory into an absolute path once, with
`Path(data_dir).resolve()`, before anything uses it.

**Confirmed by**

Restarting the server and running the client again with no other change:

```
INFO    update available: 0.0.0 -> 1.1.0 (111 bytes)
INFO    verified size and sha256
INFO    installing 1.1.0
INFO    updated 0.0.0 -> 1.1.0
exit=0
```

`tests/test_server_api.py::test_relative_data_dir_serves_artifacts` starts the app with a
relative data directory from a different working directory, so this cannot come back unnoticed.

---

## 2. A truncated file on the server was treated as a dropped connection

**Command**

```powershell
python -m pytest -q
```

**What happened**

```
FAILED tests/test_end_to_end.py::test_truncated_artifact_is_rejected
>       assert device.state["pending"] is None
E       AssertionError: assert {'phase': 'downloading', 'sha256': '6f6ce6b8...', 'version': '1.1.0'} is None
1 failed, 122 passed in 18.66s
```

Client log from the test:

```
WARNING download interrupted (connection closed after 10 of 47 bytes); retry 1/2 in 0.0s
WARNING download interrupted (server rejected the resume range; starting over); retry 2/2 in 0.0s
ERROR   update failed at stage 'download': download incomplete after 3 attempt(s): ...
```

**What was checked**

- The test cuts the stored artifact down to 10 bytes; the signed manifest says 47.
- The device was safe: still 1.0.0, `app.data` untouched. Only the bookkeeping was wrong.
- But `pending.phase` stayed `downloading` with the 10-byte `.part` kept, which means "resume
  next time". Every later run would download the same 10 bytes, ask for byte 10 onwards, get
  `416 Range Not Satisfiable`, and fail again: stuck forever on a file that can never complete.

**Cause**

The downloader only counted the bytes it received. "Got fewer bytes than expected" was always
treated as a network drop (resumable). The server had said up front, in `Content-Length`, that
it would only send 10 bytes: a server holding the wrong file, which retrying cannot fix.

**Fix**

Before reading the body, compare `offset + Content-Length` with the signed size. If they
differ, raise a non-resumable `DownloadError`; the partial file is deleted and `pending` is
cleared. A genuinely dropped connection still has the correct `Content-Length` and is resumed.

**Confirmed by**

`129 passed`. The truncated-file test also asserts the staging folder is empty and the report
says `server's file is 10 bytes`; both resume tests still pass. Because the "too much data" case
now fails at the same header check, `tests/test_download.py` streams a body with **no**
`Content-Length` to make sure the byte counter still stops a server that never ends.

---

## 3. Demo script could not publish: signing key not found

**Command**

```powershell
python scripts/demo.py
```

**What happened**

```
== 2. Fresh device installs the first release
  $ ota.admin publish 1.0.0 %TEMP%\ota-demo-e207hsow\files\app-1.0.0.txt --notes first release
    error: signing key keys\signing.key not found; run 'python -m ota.admin keygen'
```

**Cause**

A bug in the demo script, not in the system. The demo creates its keys in a temporary folder
so it never touches the real `./keys`, but its `publish` calls did not pass `--key`, so
`publish` fell back to its default `keys/signing.key`, which does not exist on a clean checkout.

**Fix**

The demo's `publish()` helper always passes `--key <tmp>/keys/signing.key`, unless a scenario
passes its own key (the forged-signature scenario uses an attacker key).

**Confirmed by**

`python scripts/demo.py` → all scenarios passed.

---

## 4. Two new tests failed reading a state.json that did not exist

**Command**

```powershell
python -m pytest -q
```

**What happened**

```
FileNotFoundError: [Errno 2] No such file or directory: '...\test_another_devices_token_is_0\device-001\state.json'
FAILED tests/test_end_to_end.py::test_wrong_tenant_or_model_release_is_never_installed
FAILED tests/test_end_to_end.py::test_another_devices_token_is_refused - File...
2 failed, 235 passed in 50.13s
```

Client log of the second test (the behaviour under test was correct):

```
INFO    device device-001 (acme/thermo-v1) runs 0.0.0; checking for updates
ERROR   server says this token belongs to a different device (HTTP 403); device unchanged
```

**What was checked**

- Both tests use a brand-new device that never installs anything: one gets `204 No Content`
  (no release for its tenant/model), the other gets `403`.
- The client writes `state.json` only when something happens (a download starts, a result is
  recorded). For these two devices nothing happened, so there is no file, which is correct:
  a missing state file already means "version 0.0.0, nothing pending" (`StateFile.load`).

**Cause**

A bug in the test helper `Device.state`, which assumed `state.json` always exists. Every older
test installed something first, so the assumption had never been exercised.

**Fix**

`Device.state` returns the client's own defaults when the file is missing. The client is
unchanged.

**Confirmed by**

```
python -m pytest -q
237 passed in 50.58s
```

---

## 1b. Misleading "partial download" message (side finding from entry 1)

In entry 1, the run after the failure printed `found a partial download of 1.1.0; it will be
resumed`, but no bytes had ever been written (every attempt failed with HTTP 500 before the
body). The message now checks for the `.part` file and says either "found N bytes of an
unfinished download" or "previous download did not finish; will retry".
