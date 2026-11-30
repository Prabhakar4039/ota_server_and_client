# Debugging log

Every real failure hit while building the system, written down before the fix: the exact
command, what happened, what was checked, the cause, the fix, and how the fix was confirmed.
All runs were on Windows 11, Python 3.13.1, from the repository root.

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

- The blob exists at `ota-system\var\blobs\eaa9fca93d6c...` (the admin tool wrote it there).
- The server's `path.is_file()` check passed, otherwise it would have returned 404, not 500.
- But the path in the error is `ota-system\ota\server\var\...`: the `ota\server` part is wrong.

**Cause**

`--data-dir` defaults to the relative path `var`. Python's `Path.is_file()` resolves a relative
path against the current working directory (the repo root), which is correct. Flask's
`send_file()` resolves a relative path against the application's `root_path`, which is the
package folder `ota\server`. The two checks looked at two different folders.

**Fix**

`create_app()` now turns the data directory into an absolute path once, with
`Path(data_dir).resolve()`, before anything uses it. Every later path is absolute, so the
working directory and Flask's `root_path` no longer matter.

**Confirmed by**

Restarted the server and ran the client again with no other change:

```
INFO    update available: 0.0.0 -> 1.1.0 (111 bytes)
INFO    verified size and sha256
INFO    installing 1.1.0
INFO    updated 0.0.0 -> 1.1.0
exit=0
```

`tests/test_server_api.py::test_relative_data_dir_serves_artifacts` now starts the app with a
relative `--data-dir` from a different working directory, so this cannot come back unnoticed.
A side finding from the same run is entry 1b at the end.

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

`_download_once()` only counted the bytes it received. "Got fewer bytes than expected" was
always treated as a network drop (resumable). The server had told us up front, in the
`Content-Length` header, that it would only send 10 bytes. That is a server holding the wrong
file, not a network problem, and retrying cannot fix it.

**Fix**

Before reading the body, compare `offset + Content-Length` with the signed size. If they differ,
raise a non-resumable `DownloadError("server's file is N bytes but the signed release is M
bytes")`. The partial file is deleted and `pending` is cleared. A genuinely dropped connection
still has the correct `Content-Length` and is still resumed.

**Confirmed by**

```
python -m pytest -q
129 passed in 21.38s
```

- `test_truncated_artifact_is_rejected` now also asserts the staging folder is empty and the
  report says `server's file is 10 bytes`.
- `test_dropped_connection_is_resumed_in_the_same_run` and
  `test_unfinished_download_is_resumed_on_the_next_run` still pass, so real interruptions are
  still resumed.
- The "too much data" test now fails at the same header check, so a new
  `tests/test_download.py` streams a body with **no** `Content-Length` to make sure the byte
  counter still stops a server that never ends.

---

## 3. Demo script could not publish: signing key not found

**Command**

```powershell
python scripts/demo.py
```

**What happened**

```
== 2. Fresh device installs the first release
  $ ota.admin publish 1.0.0 C:\Users\...\ota-demo-e207hsow\files\app-1.0.0.txt --notes first release
    error: signing key keys\signing.key not found; run 'python -m ota.admin keygen'
admin command failed: ('publish', '1.0.0', ...)
```

**Cause**

A bug in the demo script, not in the system. The demo creates its keys in a temporary
folder (`keygen --out-dir <tmp>/keys`) so it never touches the real `./keys`, but its
`publish` calls did not pass `--key`. `publish` therefore fell back to its default,
`keys/signing.key` in the repo, which does not exist on a clean checkout. The error message
itself was correct and pointed straight at the cause.

**Fix**

The demo now has a `publish()` helper that always passes `--key <tmp>/keys/signing.key`,
unless the scenario passes its own key (the forged-signature scenario uses the attacker key).

**Confirmed by**

```
python scripts/demo.py
...
  12/12 scenarios passed
demo exit=0
```

Full transcript in [TEST_RESULTS.md](TEST_RESULTS.md).

---

## 1b. Misleading "partial download" message (side finding from entry 1)

In entry 1, the run after the failure printed `found a partial download of 1.1.0; it will be resumed`,
but no bytes had ever been written (every attempt failed with HTTP 500 before the body). The
message now checks for the `.part` file and says either "found N bytes of an unfinished
download" or "previous download did not finish; will retry".
