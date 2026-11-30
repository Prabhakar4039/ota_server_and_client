# Test results

> **Verification note for the revised archive:** the 237-pass transcript below is the result
> recorded before three regression tests were added. In the review environment, Python
> compilation succeeds, but the runtime suite could not be rerun because Flask is not installed
> and package installation is unavailable. Run the current suite locally with `python -m pytest -v
> --cov`; the README's expected collection count is now 240. The three new tests are listed below;
> their results must be confirmed by running the current suite in an environment with dependencies.


Recorded on 1 Dec 2026, Windows 11, Python 3.13.1, from the repository root with the virtual
environment from the README. Output below is copied verbatim; only the temporary-folder path
is shortened to `%TEMP%` and the repository path to `<repo>`.

| Check | Command | Result |
|---|---|---|
| Unit, API, real-HTTP and restart tests | `python -m pytest -v --cov` | **237 passed**, 0 failed, 50.58 s |
| Coverage | (same run) | **94%** of statements + branches |
| Lint | `ruff check .` | All checks passed |
| Formatting | `ruff format --check .` | 42 files already formatted |
| Scenario demo (real server process) | `python scripts/demo.py` | **19/19 scenarios passed** |
| Fresh copy on another interpreter | README steps on Python 3.12.6 in an empty folder | see the last section |

Which test proves which requirement: [COMPLIANCE.md](COMPLIANCE.md).

## Failure scenarios covered

| Scenario | Automated test | Demo step | Device afterwards |
|---|---|---|---|
| Wrong device token | `test_wrong_token_is_rejected_and_nothing_changes` | | unchanged, exit 3 (401) |
| Another device's token | `test_another_devices_token_is_refused` | 6 | unchanged, exit 3 (403) |
| Release for another tenant / model | `test_wrong_tenant_or_model_release_is_never_installed` | 5 | not offered |
| Server unreachable | `test_server_unreachable_changes_nothing` | 17 | unchanged, exit 2 |
| Artifact corrupted (same size) | `test_corrupted_artifact_is_rejected` | 12 | unchanged, `.part` deleted |
| Artifact truncated / too big on the server | `test_truncated_artifact_is_rejected`, `test_server_file_bigger_than_signed_size_is_refused` | | unchanged |
| Wrong signing key | `test_release_signed_with_the_wrong_key_is_refused` | 13 | unchanged |
| Broken build (signed, hash OK) | `test_broken_build_is_rejected_before_activation` | 11 | **never activated** |
| Activation fails after backup / after swap | `test_activation_failure_rolls_back[...]` | 8 | rolled back |
| First install fails | `test_failed_first_install_leaves_no_half_installed_file` | | no `app.data` left |
| Power loss right after the swap | `test_crash_during_activation_is_recovered_on_next_start` | 9–10 | rolled back on next start, then updated |
| Status report cannot be sent | `test_failed_report_is_queued_and_sent_on_the_next_run` | 16 | report queued, delivered next run, counted once |
| Report made while the server is down | `test_report_made_while_the_server_is_down_is_delivered_later` | | delivered when the server returns |
| Connection drops mid-download | `test_dropped_connection_is_resumed_in_the_same_run`, `…_on_the_next_run` | 15 | resumed at byte 65536 |
| Server restart | `test_everything_survives_a_server_restart` | 18 | server data identical after restart |

Note on demo step 17: on Windows each connection attempt to a closed localhost port takes about
2 seconds before it is refused, so the three attempts span about 6 seconds. On macOS/Linux the
refusal is immediate.

## Demo transcript

`python scripts/demo.py`

```
== 1. Set up: signing keys, server (seeds 3 devices + admin token), provision device-001
  $ ota.admin keygen --out-dir %TEMP%\ota-demo-cwsoj62d\keys
    private key: %TEMP%\ota-demo-cwsoj62d\keys\signing.key  (keep secret; never copy it to a device)
    public key:  %TEMP%\ota-demo-cwsoj62d\keys\signing.pub  (install this on every device)
  server running at http://127.0.0.1:65258 (data: var/)
    credentials written: admin.token, device-001.json, device-002.json, device-003.json
  $ ota.admin provision device-001 %TEMP%\ota-demo-cwsoj62d\device-001 --public-key %TEMP%\ota-demo-cwsoj62d\keys\signing.pub
    provisioned device-001 in %TEMP%\ota-demo-cwsoj62d\device-001: identity.json + signing.pub

== 2. Fresh device installs the first release
  $ ota.admin publish 1.0.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.0.0.txt --tenant acme --model thermo-v1 --notes first release --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.0.0 for acme/thermo-v1 to 100% of devices (release id 1): 90 bytes, sha256 eaa9fca93d6c8851...
  $ ota.client update --device-dir device-001
    02:41:07 INFO    device device-001 (acme/thermo-v1) runs 0.0.0; checking for updates
    02:41:07 INFO    update available: 0.0.0 -> 1.0.0 (90 bytes)
    02:41:07 INFO    verified size and sha256
    02:41:07 INFO    candidate passed its health check
    02:41:07 INFO    activating 1.0.0
    02:41:07 INFO    updated 0.0.0 -> 1.0.0
    02:41:07 INFO    delivered 1 status report(s) to the server
  => PASS: exit 0, device-001 on 1.0.0

== 3. Normal update
  $ ota.admin publish 1.1.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.1.0.txt --tenant acme --model thermo-v1 --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.1.0 for acme/thermo-v1 to 100% of devices (release id 2): 111 bytes, sha256 cd5bc10e472f6192...
  $ ota.client update --device-dir device-001
    02:41:08 INFO    device device-001 (acme/thermo-v1) runs 1.0.0; checking for updates
    02:41:08 INFO    update available: 1.0.0 -> 1.1.0 (111 bytes)
    02:41:08 INFO    verified size and sha256
    02:41:08 INFO    candidate passed its health check
    02:41:08 INFO    activating 1.1.0
    02:41:08 INFO    updated 1.0.0 -> 1.1.0
    02:41:08 INFO    delivered 1 status report(s) to the server
  => PASS: exit 0, device-001 on 1.1.0

== 4. Nothing new: server answers 204, already up to date
  $ ota.client update --device-dir device-001
    02:41:08 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:08 INFO    already up to date
  => PASS: exit 0, device-001 on 1.1.0

== 5. Other tenant / other hardware model: not offered acme/thermo-v1 releases
  $ ota.admin provision device-002 %TEMP%\ota-demo-cwsoj62d\device-002 --public-key %TEMP%\ota-demo-cwsoj62d\keys\signing.pub
    provisioned device-002 in %TEMP%\ota-demo-cwsoj62d\device-002: identity.json + signing.pub
  $ ota.admin provision device-003 %TEMP%\ota-demo-cwsoj62d\device-003 --public-key %TEMP%\ota-demo-cwsoj62d\keys\signing.pub
    provisioned device-003 in %TEMP%\ota-demo-cwsoj62d\device-003: identity.json + signing.pub
  $ ota.client update --device-dir device-002
    02:41:09 INFO    device device-002 (acme/thermo-v2) runs 0.0.0; checking for updates
    02:41:09 INFO    already up to date
  => PASS: exit 0, device-002 on 0.0.0

  $ ota.client update --device-dir device-003
    02:41:09 INFO    device device-003 (globex/thermo-v1) runs 0.0.0; checking for updates
    02:41:09 INFO    already up to date
  => PASS: exit 0, device-003 on 0.0.0

== 6. Wrong credentials: another device's token is refused (403)
  $ ota.client update --device-dir device-001
    02:41:10 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:10 ERROR   server says this token belongs to a different device (HTTP 403); device unchanged
  => PASS: exit 3, device-001 on 1.1.0

== 7. Staged rollout at 0% holds a release back
  $ ota.admin publish 1.2.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.2.0.txt --tenant acme --model thermo-v1 --rollout 0 --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.2.0 for acme/thermo-v1 to 0% of devices (release id 3): 130 bytes, sha256 0595768b191c60a1...
  $ ota.client update --device-dir device-001
    02:41:10 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:10 INFO    already up to date
  => PASS: exit 0, device-001 on 1.1.0

  $ ota.admin rollout 1.2.0 100 --tenant acme --model thermo-v1
    1.2.0 for acme/thermo-v1 now offered to 100% of devices
== 8. Activation fails right after the swap -> automatic rollback
  $ ota.client update --device-dir device-001   (OTA_FAULT=after-swap)
    02:41:11 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:11 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    02:41:11 INFO    verified size and sha256
    02:41:11 INFO    candidate passed its health check
    02:41:11 INFO    activating 1.2.0
    02:41:11 ERROR   activation failed: injected fault at 'after-swap'
    02:41:11 WARNING rolled back: previous app.data restored
    02:41:11 ERROR   update rolled back at stage 'install': injected fault at 'after-swap'
    02:41:11 INFO    delivered 1 status report(s) to the server
  => PASS: exit 1, device-001 on 1.1.0

== 9. Power loss right after the swap (process killed)
  $ ota.client update --device-dir device-001   (OTA_FAULT=crash-after-swap)
    02:41:11 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:11 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    02:41:11 INFO    verified size and sha256
    02:41:11 INFO    candidate passed its health check
    02:41:11 INFO    activating 1.2.0
    (process exited with code 99; app.data now holds 1.2.0)
  => PASS: exit 99, device-001 on 1.1.0

== 10. Next start recovers (rollback), then installs cleanly
  $ ota.client update --device-dir device-001
    02:41:11 WARNING previous install of 1.2.0 was interrupted; rolling back to 1.1.0
    02:41:11 WARNING rolled back: previous app.data restored
    02:41:11 ERROR   update rolled back at stage 'recovery': install was interrupted (crash or power loss)
    02:41:11 INFO    delivered 1 status report(s) to the server
    02:41:11 INFO    device device-001 (acme/thermo-v1) runs 1.1.0; checking for updates
    02:41:11 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    02:41:11 INFO    verified size and sha256
    02:41:11 INFO    candidate passed its health check
    02:41:11 INFO    activating 1.2.0
    02:41:11 INFO    updated 1.1.0 -> 1.2.0
    02:41:11 INFO    delivered 1 status report(s) to the server
  => PASS: exit 0, device-001 on 1.2.0

== 11. Broken build: health check rejects the candidate BEFORE activation
  $ ota.admin publish 1.3.0 <repo>\samples\app-1.3.0-broken.txt --tenant acme --model thermo-v1 --notes built from 1.2.0 sources --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.3.0 for acme/thermo-v1 to 100% of devices (release id 4): 236 bytes, sha256 17dc653d4a52b8ef...
  $ ota.client update --device-dir device-001
    02:41:12 INFO    device device-001 (acme/thermo-v1) runs 1.2.0; checking for updates
    02:41:12 INFO    update available: 1.2.0 -> 1.3.0 (236 bytes)
    02:41:12 INFO    verified size and sha256
    02:41:12 ERROR   update failed at stage 'health': candidate says app_version 1.2.0 but the release is 1.3.0
    02:41:12 INFO    delivered 1 status report(s) to the server
  => PASS: exit 1, device-001 on 1.2.0

  $ ota.admin revoke 1.3.0 --tenant acme --model thermo-v1
    1.3.0 for acme/thermo-v1 revoked: no longer offered or downloadable
== 12. Artifact corrupted on the server -> hash mismatch
  $ ota.admin publish 1.4.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.4.0.txt --tenant acme --model thermo-v1 --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.4.0 for acme/thermo-v1 to 100% of devices (release id 5): 47 bytes, sha256 91af7b7570caa1a3...
    (overwrote the stored artifact with same-size, different bytes)
  $ ota.client update --device-dir device-001
    02:41:13 INFO    device device-001 (acme/thermo-v1) runs 1.2.0; checking for updates
    02:41:13 INFO    update available: 1.2.0 -> 1.4.0 (47 bytes)
    02:41:13 ERROR   update failed at stage 'verify': sha256 mismatch: expected 91af7b7570caa1a3..., got 94ff5ba03f9a5d27...
    02:41:13 INFO    delivered 1 status report(s) to the server
  => PASS: exit 1, device-001 on 1.2.0

== 13. Release signed with someone else's key -> refused
  $ ota.admin keygen --out-dir %TEMP%\ota-demo-cwsoj62d\attacker
    private key: %TEMP%\ota-demo-cwsoj62d\attacker\signing.key  (keep secret; never copy it to a device)
    public key:  %TEMP%\ota-demo-cwsoj62d\attacker\signing.pub  (install this on every device)
  $ ota.admin publish 1.5.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.5.0.txt --tenant acme --model thermo-v1 --key %TEMP%\ota-demo-cwsoj62d\attacker\signing.key
    published 1.5.0 for acme/thermo-v1 to 100% of devices (release id 6): 47 bytes, sha256 1a2cbe187d83cfb8...
  $ ota.client update --device-dir device-001
    02:41:14 INFO    device device-001 (acme/thermo-v1) runs 1.2.0; checking for updates
    02:41:14 ERROR   update failed at stage 'verify': manifest signature is invalid; this release was not signed by the publisher
    02:41:14 INFO    delivered 1 status report(s) to the server
  => PASS: exit 1, device-001 on 1.2.0

== 14. Bad releases revoked -> no longer offered
  $ ota.admin revoke 1.4.0 --tenant acme --model thermo-v1
    1.4.0 for acme/thermo-v1 revoked: no longer offered or downloadable
  $ ota.admin revoke 1.5.0 --tenant acme --model thermo-v1
    1.5.0 for acme/thermo-v1 revoked: no longer offered or downloadable
  $ ota.client update --device-dir device-001
    02:41:15 INFO    device device-001 (acme/thermo-v1) runs 1.2.0; checking for updates
    02:41:15 INFO    already up to date
  => PASS: exit 0, device-001 on 1.2.0

== 15. Connection drops mid-download -> resumed, not restarted
  $ ota.admin publish 1.6.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.6.0.txt --tenant acme --model thermo-v1 --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.6.0 for acme/thermo-v1 to 100% of devices (release id 7): 500047 bytes, sha256 14dc6eb134c78946...
  $ ota.client update --device-dir device-001   (OTA_FAULT=download-interrupt)
    02:41:15 INFO    device device-001 (acme/thermo-v1) runs 1.2.0; checking for updates
    02:41:15 INFO    update available: 1.2.0 -> 1.6.0 (500047 bytes)
    02:41:15 WARNING download interrupted (injected fault at 'download-interrupt'); retry 1/2 in 0.1s
    02:41:16 INFO    resuming download at byte 65536 of 500047
    02:41:16 INFO    verified size and sha256
    02:41:16 INFO    candidate passed its health check
    02:41:16 INFO    activating 1.6.0
    02:41:16 INFO    updated 1.2.0 -> 1.6.0
    02:41:16 INFO    delivered 1 status report(s) to the server
  => PASS: exit 0, device-001 on 1.6.0

== 16. Status report cannot be sent -> queued in state.json, delivered next run
  $ ota.admin publish 1.7.0 %TEMP%\ota-demo-cwsoj62d\files\app-1.7.0.txt --tenant acme --model thermo-v1 --key %TEMP%\ota-demo-cwsoj62d\keys\signing.key
    published 1.7.0 for acme/thermo-v1 to 100% of devices (release id 8): 47 bytes, sha256 3b385afcfe06cb9e...
  $ ota.client update --device-dir device-001   (OTA_FAULT=report-send)
    02:41:16 INFO    device device-001 (acme/thermo-v1) runs 1.6.0; checking for updates
    02:41:16 INFO    update available: 1.6.0 -> 1.7.0 (47 bytes)
    02:41:16 INFO    verified size and sha256
    02:41:16 INFO    candidate passed its health check
    02:41:16 INFO    activating 1.7.0
    02:41:16 INFO    updated 1.6.0 -> 1.7.0
    02:41:16 WARNING could not send status report (injected fault at 'report-send')
    02:41:16 WARNING 1 status report(s) kept for the next run
  => PASS: exit 0, device-001 on 1.7.0; 1 queued

  $ ota.client update --device-dir device-001
    02:41:16 INFO    1 status report(s) waiting from earlier runs; sending
    02:41:16 INFO    delivered 1 status report(s) to the server
    02:41:16 INFO    device device-001 (acme/thermo-v1) runs 1.7.0; checking for updates
    02:41:17 INFO    already up to date
  => PASS: exit 0, device-001 on 1.7.0; 0 queued

== 17. Server down -> device unchanged
  server stopped
  $ ota.client update --device-dir device-001
    02:41:17 INFO    device device-001 (acme/thermo-v1) runs 1.7.0; checking for updates
    02:41:19 WARNING update check failed (ConnectionError); retry 1/2 in 0.1s
    02:41:21 WARNING update check failed (ConnectionError); retry 2/2 in 0.2s
    02:41:23 ERROR   cannot reach update server at http://127.0.0.1:65258 after 3 attempt(s) (ConnectionError); device unchanged
  => PASS: exit 2, device-001 on 1.7.0

== 18. Server restarted on the same data -> nothing lost
  server running at http://127.0.0.1:65258 (data: var/)
  $ ota.client update --device-dir device-001
    02:41:24 INFO    device device-001 (acme/thermo-v1) runs 1.7.0; checking for updates
    02:41:24 INFO    already up to date
  => PASS: exit 0, device-001 on 1.7.0; server still records device-001 on 1.7.0

== 19. Server view: devices and every report they sent
  $ ota.admin devices
    DEVICE      TENANT  MODEL      VERSION  LAST STATUS  LAST SEEN
    ----------  ------  ---------  -------  -----------  -------------------------
    device-001  acme    thermo-v1  1.7.0    success      2026-11-30T21:11:24+00:00
    device-002  acme    thermo-v2  0.0.0                 2026-11-30T21:11:09+00:00
    device-003  globex  thermo-v1  0.0.0                 2026-11-30T21:11:09+00:00
  $ ota.admin reports
    TIME                       DEVICE      FROM   TO     NOW ON  STATUS       STAGE     ERROR
    -------------------------  ----------  -----  -----  ------  -----------  --------  ---------------------------------------------------------------------------
    2026-11-30T21:11:16+00:00  device-001  1.6.0  1.7.0  1.7.0   success
    2026-11-30T21:11:16+00:00  device-001  1.2.0  1.6.0  1.6.0   success
    2026-11-30T21:11:14+00:00  device-001  1.2.0  1.5.0  1.2.0   failed       verify    manifest signature is invalid; this release was not signed by the publisher
    2026-11-30T21:11:13+00:00  device-001  1.2.0  1.4.0  1.2.0   failed       verify    sha256 mismatch: expected 91af7b7570caa1a3..., got 94ff5ba03f9a5d27...
    2026-11-30T21:11:12+00:00  device-001  1.2.0  1.3.0  1.2.0   failed       health    candidate says app_version 1.2.0 but the release is 1.3.0
    2026-11-30T21:11:11+00:00  device-001  1.1.0  1.2.0  1.2.0   success
    2026-11-30T21:11:11+00:00  device-001  1.1.0  1.2.0  1.1.0   rolled_back  recovery  install was interrupted (crash or power loss)
    2026-11-30T21:11:11+00:00  device-001  1.1.0  1.2.0  1.1.0   rolled_back  install   injected fault at 'after-swap'
    2026-11-30T21:11:08+00:00  device-001  1.0.0  1.1.0  1.1.0   success
    2026-11-30T21:11:07+00:00  device-001  0.0.0  1.0.0  1.0.0   success

  server stopped
== Summary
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

## pytest (verbose) and coverage

`python -m pytest -v --cov`

```
============================= test session starts =============================
platform win32 -- Python 3.13.1, pytest-9.2.0, pluggy-1.7.0 -- <repo>\.venv\Scripts\python.exe
rootdir: <repo>
configfile: pyproject.toml
testpaths: tests
plugins: cov-7.1.0
collecting ... collected 237 items

tests/test_admin.py::test_keygen_creates_both_keys_and_refuses_to_overwrite PASSED [  0%]
tests/test_admin.py::test_publish_stores_the_artifact_then_registers_it_over_http PASSED [  0%]
tests/test_admin.py::test_published_versions_are_immutable PASSED        [  1%]
tests/test_admin.py::test_publish_rejects_bad_input[args0-invalid version] PASSED [  1%]
tests/test_admin.py::test_publish_rejects_bad_input[args1-invalid tenant] PASSED [  2%]
tests/test_admin.py::test_publish_rejects_bad_input[args2-invalid hardware model] PASSED [  2%]
tests/test_admin.py::test_publish_rejects_bad_input[args3-between 0 and 100] PASSED [  2%]
tests/test_admin.py::test_publish_rejects_bad_input[args4-file not found] PASSED [  3%]
tests/test_admin.py::test_publish_rejects_bad_input[args5-is empty] PASSED [  3%]
tests/test_admin.py::test_publish_rejects_bad_input[args6-run 'python -m ota.admin keygen'] PASSED [  4%]
tests/test_admin.py::test_publish_needs_a_running_server PASSED          [  4%]
tests/test_admin.py::test_wrong_admin_token_is_refused PASSED            [  5%]
tests/test_admin.py::test_missing_admin_token_is_explained PASSED        [  5%]
tests/test_admin.py::test_rollout_and_revoke PASSED                      [  5%]
tests/test_admin.py::test_provision_loads_identity_and_public_key PASSED [  6%]
tests/test_admin.py::test_provision_unknown_device_fails[device-999] PASSED [  6%]
tests/test_admin.py::test_provision_unknown_device_fails[bad id] PASSED  [  7%]
tests/test_admin.py::test_listing_commands_print_tables PASSED           [  7%]
tests/test_download.py::test_stream_longer_than_the_signed_size_is_cut_off PASSED [  8%]
tests/test_download.py::test_server_that_ignores_range_restarts_cleanly PASSED [  8%]
tests/test_download.py::test_wrong_content_range_is_refused PASSED       [  8%]
tests/test_download.py::test_http_404_is_not_retried PASSED              [  9%]
tests/test_download.py::test_already_complete_partial_is_not_downloaded_again PASSED [  9%]
tests/test_download.py::test_update_check_sends_the_token_and_understands_204 PASSED [ 10%]
tests/test_download.py::test_non_json_update_response_is_a_protocol_error PASSED [ 10%]
tests/test_download.py::test_credential_rejections_are_auth_errors[unauthorized-HTTP 401] PASSED [ 10%]
tests/test_download.py::test_credential_rejections_are_auth_errors[forbidden-HTTP 403] PASSED [ 11%]
tests/test_download.py::test_status_send_outcomes PASSED                 [ 11%]
tests/test_end_to_end.py::test_fresh_device_installs_the_newest_release PASSED [ 12%]
tests/test_end_to_end.py::test_update_then_up_to_date PASSED             [ 12%]
tests/test_end_to_end.py::test_devices_only_get_releases_for_their_own_tenant_and_model PASSED [ 13%]
tests/test_end_to_end.py::test_wrong_tenant_or_model_release_is_never_installed PASSED [ 13%]
tests/test_end_to_end.py::test_staged_rollout_and_revoke PASSED          [ 13%]
tests/test_end_to_end.py::test_server_unreachable_changes_nothing PASSED [ 14%]
tests/test_end_to_end.py::test_corrupted_artifact_is_rejected PASSED     [ 14%]
tests/test_end_to_end.py::test_truncated_artifact_is_rejected PASSED     [ 15%]
tests/test_end_to_end.py::test_server_file_bigger_than_signed_size_is_refused PASSED [ 15%]
tests/test_end_to_end.py::test_release_signed_with_the_wrong_key_is_refused PASSED [ 16%]
tests/test_end_to_end.py::test_wrong_token_is_rejected_and_nothing_changes PASSED [ 16%]
tests/test_end_to_end.py::test_another_devices_token_is_refused PASSED   [ 16%]
tests/test_end_to_end.py::test_unprovisioned_device_is_a_local_error PASSED [ 17%]
tests/test_end_to_end.py::test_missing_public_key_is_a_local_error PASSED [ 17%]
tests/test_end_to_end.py::test_corrupt_state_file_is_a_local_error PASSED [ 18%]
tests/test_end_to_end.py::test_broken_build_is_rejected_before_activation PASSED [ 18%]
tests/test_end_to_end.py::test_injected_health_check_failure_never_activates PASSED [ 18%]
tests/test_end_to_end.py::test_activation_failure_rolls_back[after-backup] PASSED [ 19%]
tests/test_end_to_end.py::test_activation_failure_rolls_back[after-swap] PASSED [ 19%]
tests/test_end_to_end.py::test_failed_first_install_leaves_no_half_installed_file PASSED [ 20%]
tests/test_end_to_end.py::test_crash_during_activation_is_recovered_on_next_start PASSED [ 20%]
tests/test_end_to_end.py::test_failed_report_is_queued_and_sent_on_the_next_run PASSED [ 21%]
tests/test_end_to_end.py::test_report_made_while_the_server_is_down_is_delivered_later PASSED [ 21%]
tests/test_end_to_end.py::test_dropped_connection_is_resumed_in_the_same_run PASSED [ 21%]
tests/test_end_to_end.py::test_unfinished_download_is_resumed_on_the_next_run PASSED [ 22%]
tests/test_end_to_end.py::test_leftover_download_of_another_release_is_removed PASSED [ 22%]
tests/test_end_to_end.py::test_status_command PASSED                     [ 23%]
tests/test_health.py::test_healthy_candidate_passes PASSED               [ 23%]
tests/test_health.py::test_comments_and_blank_lines_are_allowed PASSED   [ 24%]
tests/test_health.py::test_broken_candidates_fail[app_name = x\n-missing app_version] PASSED [ 24%]
tests/test_health.py::test_broken_candidates_fail[app_version = 1.1.0\n-missing app_name] PASSED [ 24%]
tests/test_health.py::test_broken_candidates_fail[app_name =\napp_version = 1.1.0\n-missing app_name] PASSED [ 25%]
tests/test_health.py::test_broken_candidates_fail[app_name = x\napp_version = 1.2.0\n-says app_version 1.2.0 but the release is 1.1.0] PASSED [ 25%]
tests/test_health.py::test_broken_candidates_fail[app_name = x\napp_version = 1.1.0\nthis is not config\n-line 3] PASSED [ 26%]
tests/test_health.py::test_broken_candidates_fail[app_name = x\napp_version = 1.1.0\nBad Key = 1\n-line 3] PASSED [ 26%]
tests/test_health.py::test_broken_candidates_fail[-missing app_name, app_version] PASSED [ 27%]
tests/test_health.py::test_binary_candidate_fails PASSED                 [ 27%]
tests/test_health.py::test_injected_fault_fails_the_check PASSED         [ 27%]
tests/test_health.py::test_sample_artifacts_are_healthy[1.0.0] PASSED    [ 28%]
tests/test_health.py::test_sample_artifacts_are_healthy[1.1.0] PASSED    [ 28%]
tests/test_health.py::test_sample_artifacts_are_healthy[1.2.0] PASSED    [ 29%]
tests/test_health.py::test_sample_broken_build_is_rejected PASSED        [ 29%]
tests/test_offer_validation.py::test_valid_offer_passes PASSED           [ 29%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes0-downgrade protection] PASSED [ 30%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes1-downgrade protection] PASSED [ 30%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes2-version] PASSED [ 31%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes3-release is for globex/thermo-v1] PASSED [ 31%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes4-release is for acme/thermo-v2] PASSED [ 32%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes5-outside] PASSED [ 32%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes6-outside] PASSED [ 32%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes7-outside] PASSED [ 33%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes8-outside] PASSED [ 33%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes9-sha256] PASSED [ 34%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes10-unexpected fields] PASSED [ 34%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes11-download_url] PASSED [ 35%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes12-download_url] PASSED [ 35%]
tests/test_offer_validation.py::test_manifest_changed_after_signing_is_refused PASSED [ 35%]
tests/test_offer_validation.py::test_missing_signature_is_refused[None] PASSED [ 36%]
tests/test_offer_validation.py::test_missing_signature_is_refused[] PASSED [ 36%]
tests/test_offer_validation.py::test_missing_signature_is_refused[5] PASSED [ 37%]
tests/test_offer_validation.py::test_missing_manifest_is_refused PASSED  [ 37%]
tests/test_persistence.py::test_everything_survives_a_server_restart PASSED [ 37%]
tests/test_selection.py::test_id_population_has_1000_plus_ids_including_alphabetic_ones PASSED [ 38%]
tests/test_selection.py::test_newest_newer_release_wins_regardless_of_order PASSED [ 38%]
tests/test_selection.py::test_nothing_newer_means_no_update PASSED       [ 39%]
tests/test_selection.py::test_tenant_and_model_must_both_match[acme-thermo-v1-1.1.0] PASSED [ 39%]
tests/test_selection.py::test_tenant_and_model_must_both_match[acme-thermo-v2-None] PASSED [ 40%]
tests/test_selection.py::test_tenant_and_model_must_both_match[globex-thermo-v1-None] PASSED [ 40%]
tests/test_selection.py::test_tenant_and_model_must_both_match[globex-thermo-v2-None] PASSED [ 40%]
tests/test_selection.py::test_each_target_gets_its_own_newest_release PASSED [ 41%]
tests/test_selection.py::test_revoked_releases_are_skipped PASSED        [ 41%]
tests/test_selection.py::test_device_outside_a_partial_rollout_falls_back_to_older_release PASSED [ 42%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[0-0.0-0.0-numeric-ids] PASSED [ 42%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[0-0.0-0.0-alphabetic-ids] PASSED [ 43%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[25-0.2-0.3-numeric-ids] PASSED [ 43%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[25-0.2-0.3-alphabetic-ids] PASSED [ 43%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[100-1.0-1.0-numeric-ids] PASSED [ 44%]
tests/test_selection.py::test_rollout_share_at_0_25_and_100_percent[100-1.0-1.0-alphabetic-ids] PASSED [ 44%]
tests/test_selection.py::test_bucket_is_deterministic_and_in_range PASSED [ 45%]
tests/test_selection.py::test_raising_a_rollout_only_adds_devices PASSED [ 45%]
tests/test_server_api.py::test_healthz_needs_no_auth PASSED              [ 45%]
tests/test_server_api.py::test_three_devices_are_seeded_each_with_its_own_credential PASSED [ 46%]
tests/test_server_api.py::test_seeding_happens_only_once PASSED          [ 46%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[no-token-get-/releases] PASSED [ 47%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[no-token-post-/releases] PASSED [ 47%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[no-token-patch-/releases/1] PASSED [ 48%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[no-token-get-/devices] PASSED [ 48%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[no-token-get-/reports] PASSED [ 48%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[wrong-token-get-/releases] PASSED [ 49%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[wrong-token-post-/releases] PASSED [ 49%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[wrong-token-patch-/releases/1] PASSED [ 50%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[wrong-token-get-/devices] PASSED [ 50%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[wrong-token-get-/reports] PASSED [ 51%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[device-token-get-/releases] PASSED [ 51%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[device-token-post-/releases] PASSED [ 51%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[device-token-patch-/releases/1] PASSED [ 52%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[device-token-get-/devices] PASSED [ 52%]
tests/test_server_api.py::test_admin_routes_need_the_admin_token[device-token-get-/reports] PASSED [ 53%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-token-get-/device/next?device_id=device-001&current_version=1.0.0] PASSED [ 53%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-token-get-/artifacts/6f6ce6b8ee3ef129bc8ab96cc6c6359ac0971aa322ec6bf7b50209b3e6f2d962] PASSED [ 54%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-token-post-/device/status] PASSED [ 54%]
tests/test_server_api.py::test_device_routes_need_a_device_token[wrong-token-get-/device/next?device_id=device-001&current_version=1.0.0] PASSED [ 54%]
tests/test_server_api.py::test_device_routes_need_a_device_token[wrong-token-get-/artifacts/6f6ce6b8ee3ef129bc8ab96cc6c6359ac0971aa322ec6bf7b50209b3e6f2d962] PASSED [ 55%]
tests/test_server_api.py::test_device_routes_need_a_device_token[wrong-token-post-/device/status] PASSED [ 55%]
tests/test_server_api.py::test_device_routes_need_a_device_token[admin-token-get-/device/next?device_id=device-001&current_version=1.0.0] PASSED [ 56%]
tests/test_server_api.py::test_device_routes_need_a_device_token[admin-token-get-/artifacts/6f6ce6b8ee3ef129bc8ab96cc6c6359ac0971aa322ec6bf7b50209b3e6f2d962] PASSED [ 56%]
tests/test_server_api.py::test_device_routes_need_a_device_token[admin-token-post-/device/status] PASSED [ 56%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-bearer-prefix-get-/device/next?device_id=device-001&current_version=1.0.0] PASSED [ 57%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-bearer-prefix-get-/artifacts/6f6ce6b8ee3ef129bc8ab96cc6c6359ac0971aa322ec6bf7b50209b3e6f2d962] PASSED [ 57%]
tests/test_server_api.py::test_device_routes_need_a_device_token[no-bearer-prefix-post-/device/status] PASSED [ 58%]
tests/test_server_api.py::test_device_cannot_check_updates_as_another_device PASSED [ 58%]
tests/test_server_api.py::test_device_cannot_report_as_another_device PASSED [ 59%]
tests/test_server_api.py::test_create_release PASSED                     [ 59%]
tests/test_server_api.py::test_duplicate_release_is_409_but_other_targets_may_reuse_the_version PASSED [ 59%]
tests/test_server_api.py::test_invalid_release_is_400[overrides0-tenant] PASSED [ 60%]
tests/test_server_api.py::test_invalid_release_is_400[overrides1-tenant] PASSED [ 60%]
tests/test_server_api.py::test_invalid_release_is_400[overrides2-hardware_model] PASSED [ 61%]
tests/test_server_api.py::test_invalid_release_is_400[overrides3-version] PASSED [ 61%]
tests/test_server_api.py::test_invalid_release_is_400[overrides4-sha256] PASSED [ 62%]
tests/test_server_api.py::test_invalid_release_is_400[overrides5-size] PASSED [ 62%]
tests/test_server_api.py::test_invalid_release_is_400[overrides6-size] PASSED [ 62%]
tests/test_server_api.py::test_invalid_release_is_400[overrides7-rollout] PASSED [ 63%]
tests/test_server_api.py::test_invalid_release_is_400[overrides8-rollout] PASSED [ 63%]
tests/test_server_api.py::test_invalid_release_is_400[overrides9-rollout] PASSED [ 64%]
tests/test_server_api.py::test_invalid_release_is_400[overrides10-rollout] PASSED [ 64%]
tests/test_server_api.py::test_invalid_release_is_400[overrides11-signature] PASSED [ 64%]
tests/test_server_api.py::test_invalid_release_is_400[overrides12-signature] PASSED [ 65%]
tests/test_server_api.py::test_invalid_release_is_400[overrides13-notes] PASSED [ 65%]
tests/test_server_api.py::test_release_body_must_be_a_json_object PASSED [ 66%]
tests/test_server_api.py::test_release_without_a_stored_artifact_is_422 PASSED [ 66%]
tests/test_server_api.py::test_release_that_does_not_match_its_artifact_is_422 PASSED [ 67%]
tests/test_server_api.py::test_patch_rollout_and_revoke PASSED           [ 67%]
tests/test_server_api.py::test_invalid_patch_is_400[body0] PASSED        [ 67%]
tests/test_server_api.py::test_invalid_patch_is_400[body1] PASSED        [ 68%]
tests/test_server_api.py::test_invalid_patch_is_400[body2] PASSED        [ 68%]
tests/test_server_api.py::test_invalid_patch_is_400[body3] PASSED        [ 69%]
tests/test_server_api.py::test_invalid_patch_is_400[body4] PASSED        [ 69%]
tests/test_server_api.py::test_invalid_patch_is_400[body5] PASSED        [ 70%]
tests/test_server_api.py::test_patch_unknown_release_is_404 PASSED       [ 70%]
tests/test_server_api.py::test_offer_contains_a_signed_manifest PASSED   [ 70%]
tests/test_server_api.py::test_no_update_is_204_with_an_empty_body PASSED [ 71%]
tests/test_server_api.py::test_releases_are_matched_on_tenant_and_model PASSED [ 71%]
tests/test_server_api.py::test_each_device_gets_the_release_for_its_own_model PASSED [ 72%]
tests/test_server_api.py::test_revoked_release_is_not_offered PASSED     [ 72%]
tests/test_server_api.py::test_update_check_records_the_reported_version PASSED [ 72%]
tests/test_server_api.py::test_bad_update_checks_are_400[query0] PASSED  [ 73%]
tests/test_server_api.py::test_bad_update_checks_are_400[query1] PASSED  [ 73%]
tests/test_server_api.py::test_bad_update_checks_are_400[query2] PASSED  [ 74%]
tests/test_server_api.py::test_bad_update_checks_are_400[query3] PASSED  [ 74%]
tests/test_server_api.py::test_artifact_download_and_range_request PASSED [ 75%]
tests/test_server_api.py::test_devices_of_other_tenants_or_models_cannot_download_it PASSED [ 75%]
tests/test_server_api.py::test_revoked_artifact_cannot_be_downloaded PASSED [ 75%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[0000000000000000000000000000000000000000000000000000000000000000] PASSED [ 76%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[not-a-hash] PASSED [ 76%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA] PASSED [ 77%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[..%2f..%2fota.db] PASSED [ 77%]
tests/test_server_api.py::test_relative_data_dir_serves_artifacts PASSED [ 78%]
tests/test_server_api.py::test_status_report_is_stored_and_updates_the_device PASSED [ 78%]
tests/test_server_api.py::test_a_repeated_report_is_stored_once PASSED   [ 78%]
tests/test_server_api.py::test_bad_reports_are_400[changes0] PASSED      [ 79%]
tests/test_server_api.py::test_bad_reports_are_400[changes1] PASSED      [ 79%]
tests/test_server_api.py::test_bad_reports_are_400[changes2] PASSED      [ 80%]
tests/test_server_api.py::test_bad_reports_are_400[changes3] PASSED      [ 80%]
tests/test_server_api.py::test_bad_reports_are_400[changes4] PASSED      [ 81%]
tests/test_server_api.py::test_bad_reports_are_400[changes5] PASSED      [ 81%]
tests/test_server_api.py::test_bad_reports_are_400[changes6] PASSED      [ 81%]
tests/test_server_api.py::test_report_that_is_not_json_is_400 PASSED     [ 82%]
tests/test_server_api.py::test_unknown_route_and_wrong_method_return_json PASSED [ 82%]
tests/test_server_api.py::test_oversized_body_is_413 PASSED              [ 83%]
tests/test_server_api.py::test_credentials_never_appear_in_the_request_log PASSED [ 83%]
tests/test_signing.py::test_signature_round_trip PASSED                  [ 83%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change0] PASSED [ 84%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change1] PASSED [ 84%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change2] PASSED [ 85%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change3] PASSED [ 85%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change4] PASSED [ 86%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change5] PASSED [ 86%]
tests/test_signing.py::test_signature_from_another_key_is_rejected PASSED [ 86%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[] PASSED [ 87%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[not base64 !!] PASSED [ 87%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[dG9vIHNob3J0] PASSED [ 88%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==] PASSED [ 88%]
tests/test_signing.py::test_signature_format_check[None] PASSED          [ 89%]
tests/test_signing.py::test_signature_format_check[5] PASSED             [ 89%]
tests/test_signing.py::test_signature_format_check[] PASSED              [ 89%]
tests/test_signing.py::test_signature_format_check[c2hvcnQ=] PASSED      [ 90%]
tests/test_signing.py::test_signature_format_check[not base64 !!] PASSED [ 90%]
tests/test_signing.py::test_canonical_bytes_do_not_depend_on_key_order PASSED [ 91%]
tests/test_signing.py::test_loading_the_wrong_kind_of_key_fails PASSED   [ 91%]
tests/test_versions.py::test_parse_valid[0.0.0-expected0] PASSED         [ 91%]
tests/test_versions.py::test_parse_valid[1.4.2-expected1] PASSED         [ 92%]
tests/test_versions.py::test_parse_valid[10.20.30-expected2] PASSED      [ 92%]
tests/test_versions.py::test_parse_rejects_bad_strings[] PASSED          [ 93%]
tests/test_versions.py::test_parse_rejects_bad_strings[1] PASSED         [ 93%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2] PASSED       [ 94%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.3.4] PASSED   [ 94%]
tests/test_versions.py::test_parse_rejects_bad_strings[v1.2.3] PASSED    [ 94%]
tests/test_versions.py::test_parse_rejects_bad_strings[01.2.3] PASSED    [ 95%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.02.3] PASSED    [ 95%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.x] PASSED     [ 96%]
tests/test_versions.py::test_parse_rejects_bad_strings[ 1.2.3] PASSED    [ 96%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.3\n] PASSED   [ 97%]
tests/test_versions.py::test_parse_rejects_bad_strings[-1.2.3] PASSED    [ 97%]
tests/test_versions.py::test_non_strings_are_invalid[None] PASSED        [ 97%]
tests/test_versions.py::test_non_strings_are_invalid[123] PASSED         [ 98%]
tests/test_versions.py::test_non_strings_are_invalid[1.2] PASSED         [ 98%]
tests/test_versions.py::test_non_strings_are_invalid[value3] PASSED      [ 99%]
tests/test_versions.py::test_versions_compare_as_numbers_not_text PASSED [ 99%]
tests/test_versions.py::test_same_or_older_is_not_newer PASSED           [100%]

=============================== tests coverage ================================
_______________ coverage: platform win32, python 3.13.1-final-0 _______________

Name                      Stmts   Miss Branch BrPart  Cover   Missing
---------------------------------------------------------------------
ota\__init__.py               1      0      0      0   100%
ota\admin.py                195      4     34      2    97%   62-63, 268, 360
ota\client\__init__.py        0      0      0      0   100%
ota\client\__main__.py        2      2      0      0     0%   1-3
ota\client\api.py           129     12     48      8    89%   79, 95, 101, 117-119, 147-148, 150, 175, 192-193
ota\client\cli.py            93      6      6      0    94%   87-89, 143-145
ota\client\errors.py         28      0      2      0   100%
ota\client\faults.py         18      1      6      1    92%   35
ota\client\health.py         31      0     10      0   100%
ota\client\identity.py       31      6      8      3    77%   25, 36-37, 40, 48, 51
ota\client\installer.py      37      3     10      3    87%   50, 52, 61
ota\client\state.py          29      1      4      1    94%   46
ota\client\updater.py       200      5     52      6    96%   110-111, 197, 247, 258, 286->302, 322->315
ota\fileutil.py              27      0      2      0   100%
ota\server\__init__.py        2      0      0      0   100%
ota\server\__main__.py        2      2      0      0     0%   1-3
ota\server\app.py           229     19     72      5    92%   140, 142, 212-213, 254, 256, 301-302, 361-377
ota\server\auth.py           14      0      2      0   100%
ota\server\seed.py           23      0      4      0   100%
ota\server\selection.py      13      0      0      0   100%
ota\server\store.py         147      5     14      1    95%   237-240, 328
ota\signing.py               50      2      6      2    93%   61, 68
ota\validation.py            11      0      0      0   100%
ota\versions.py              21      0      4      0   100%
---------------------------------------------------------------------
TOTAL                      1333     68    284     32    94%
============================ 237 passed in 50.58s =============================
```

## Lint

`ruff check .` and `ruff format --check .`

```
All checks passed!
42 files already formatted
```

## Fresh copy on another interpreter

To check "runs on another laptop using only the written instructions": the submission files
only (no `.venv`, `var/`, `keys/`, `device/` or caches) were copied into an empty folder and the
README was followed step by step using **Python 3.12.6** (the code was written on 3.13.1).

```
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt      -> exit 0
python -m pytest -q                                -> 237 passed in 50.82s
python scripts/demo.py                             -> 19/19 scenarios passed
```

README section 3.1 (manual, two terminals) in the same fresh copy:

```
python -m ota.server                               (terminal 1: seeds 3 devices + admin token)

python -m ota.admin keygen
python -m ota.admin publish 1.0.0 samples/app-1.0.0.txt --tenant acme --model thermo-v1 --notes "first release"
  published 1.0.0 for acme/thermo-v1 to 100% of devices (release id 1): 90 bytes, sha256 eaa9fca93d6c8851...
python -m ota.admin provision device-001 device
python -m ota.client update                        -> updated 0.0.0 -> 1.0.0, report delivered, exit 0
python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --tenant acme --model thermo-v1
python -m ota.client update                        -> updated 1.0.0 -> 1.1.0, exit 0
python -m ota.client update                        -> already up to date (204), exit 0
python -m ota.admin publish 1.3.0 samples/app-1.3.0-broken.txt --tenant acme --model thermo-v1
python -m ota.client update                        -> update failed at stage 'health': candidate says
                                                      app_version 1.2.0 but the release is 1.3.0, exit 1
python -m ota.admin devices
  DEVICE      TENANT  MODEL      VERSION  LAST STATUS
  device-001  acme    thermo-v1  1.1.0    failed
  device-002  acme    thermo-v2  0.0.0
  device-003  globex  thermo-v1  0.0.0
```

Not yet observed: macOS and Linux. The included GitHub Actions workflow
(`.github/workflows/ci.yml`) runs lint, tests and the demo on Windows, macOS and Linux with
Python 3.10 and 3.13 on the first push. All pinned dependency versions have Python 3.10 builds.

## Regression tests added after the recorded run

The following tests were added after the 237-test transcript above. They are included in the
current expected collection of 240 tests, but are **not claimed as executed** in this review
environment:

- `tests/test_server_api.py::test_server_handles_valid_request_after_malformed_request` — a malformed
  JSON release request returns 400, and a valid release request immediately afterwards returns 201.
- `tests/test_persistence.py::test_rollout_membership_is_unchanged_after_a_real_server_restart` — records the
  25% rollout cohort for 2,000 IDs (1,000 numeric-style and 1,000 alphabetic), restarts the actual
  server process on the same data directory, and asserts the cohort is identical.
- `tests/test_server_api.py::test_unexpected_server_error_is_logged_without_leaking_exception_details` —
  verifies an unexpected exception produces a generic JSON 500 and that its sensitive exception
  message is not returned or written to the application log.

The existing request-log test was also strengthened to assert that the structured validation
message is logged while malformed request-body text and credentials are excluded.
