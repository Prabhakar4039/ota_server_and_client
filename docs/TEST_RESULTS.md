# Test results

Recorded on 30 Nov 2026, Windows 11, Python 3.13.1, from the repository root with the
virtual environment from the README. Output below is copied verbatim; only the user's
temporary-folder path is shortened to `%TEMP%`.

| Check | Command | Result |
|---|---|---|
| Unit + end-to-end tests | `python -m pytest -v --cov` | **129 passed**, 0 failed, 22.45 s |
| Coverage | (same run) | **93%** of statements + branches |
| Lint | `ruff check .` | All checks passed |
| Formatting | `ruff format --check .` | 32 files already formatted |
| Scenario demo (real server process) | `python scripts/demo.py` | **12/12 scenarios passed** |
| Fresh copy on another interpreter | README steps on Python 3.12.6 in an empty folder | **129 passed, 12/12**, manual steps OK (last section) |

## Requirement → evidence

| Assignment requirement | Where it is shown |
|---|---|
| Device checks for an update | demo steps 2–4; `test_server_api.py::test_offer_contains_a_signed_manifest`, `test_up_to_date_device_gets_no_offer` |
| Downloads it | demo steps 2–3, 12; `test_end_to_end.py::test_fresh_device_installs_the_newest_release` |
| Verifies it | demo steps 9 (hash) and 10 (signature); `test_corrupted_artifact_is_rejected`, `test_release_signed_with_the_wrong_key_is_refused`, `test_offer_validation.py` |
| Activates it safely | demo steps 6–8; `test_install_failure_rolls_back[after-backup / after-swap / health-check]`, `test_crash_during_install_is_recovered_on_next_start` |
| What happens when an update fails | Every failure test asserts the device still runs a complete version, `state.json` agrees with `app.data`, and the server received a `failed` or `rolled_back` report with the stage. Demo step 13 shows the server's report table. |
| Server handles requests | `test_server_api.py` (every endpoint, validation, Range, 404/405/400/413 JSON errors) |
| Persistent server data (SQLite) | `ota/server/store.py`; reports survive across client runs in demo step 13 |
| Happy path and failure cases checkable by a reviewer | `python scripts/demo.py`, or the manual commands in README §3 |

## Failure scenarios covered

| Scenario | Automated test | Demo step | Device afterwards |
|---|---|---|---|
| Server unreachable | `test_server_unreachable_changes_nothing` | 14 | unchanged, exit 2 |
| Server answers with non-JSON | `test_non_json_update_response_is_a_protocol_error` | | unchanged |
| Artifact corrupted (same size) | `test_corrupted_artifact_is_rejected` | 9 | unchanged, `.part` deleted |
| Artifact truncated on the server | `test_truncated_artifact_is_rejected` | | unchanged, `.part` deleted |
| Artifact bigger than signed | `test_server_file_bigger_than_signed_size_is_refused` | | unchanged |
| Endless stream, no Content-Length | `test_stream_longer_than_the_signed_size_is_cut_off` | | stops at the signed size |
| Wrong signing key | `test_release_signed_with_the_wrong_key_is_refused` | 10 | unchanged |
| Manifest edited after signing | `test_manifest_changed_after_signing_is_refused` | | unchanged |
| Downgrade / same version | `test_signed_but_unacceptable_offers_are_refused[downgrade]` | | refused |
| Wrong channel, bad size, bad hash, absolute URL | `test_signed_but_unacceptable_offers_are_refused[...]` | | refused |
| Install fails after backup / after swap / at health check | `test_install_failure_rolls_back[...]` | 6 | rolled back |
| First install fails (no old version) | `test_failed_first_install_leaves_no_half_installed_file` | | no `app.data` left |
| Power loss right after the swap | `test_crash_during_install_is_recovered_on_next_start` (real subprocess, `os._exit`) | 7–8 | rolled back on the next start, then updated |
| Connection drops mid-download | `test_dropped_connection_is_resumed_in_the_same_run` | 12 | resumed at byte 65536 |
| Download unfinished when the run ends | `test_unfinished_download_is_resumed_on_the_next_run` | | resumed on the next run |
| Leftover download of another release | `test_leftover_download_of_another_release_is_removed` | | cleaned up |
| Missing public key / corrupt state file | `test_missing_public_key_is_a_local_error`, `test_corrupt_state_file_is_a_local_error` | | exit 3, nothing touched |
| Release held at 0% rollout / revoked | `test_channels_and_staged_rollout`, `test_revoked_release_is_not_installed` | 5, 11 | not offered |

Note on demo step 14: on Windows, each connection attempt to a closed localhost port takes about
2 seconds before it is refused. That is why the three attempts span about 6 seconds. On
macOS/Linux the refusal is immediate.

## Demo transcript

`python scripts/demo.py`

```
== 1. Set up: signing keys and a running server
  $ ota.admin keygen --out-dir %TEMP%\ota-demo-1bbhnyc8\keys
    private key: %TEMP%\ota-demo-1bbhnyc8\keys\signing.key  (keep secret; never copy it to a device)
    public key:  %TEMP%\ota-demo-1bbhnyc8\keys\signing.pub  (install this on every device)
  server running at http://127.0.0.1:50485

== 2. Fresh device installs the first release
  $ ota.admin publish 1.0.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.0.0.txt --notes first release --key %TEMP%\ota-demo-1bbhnyc8\keys\signing.key
    published 1.0.0 on 'stable' to 100% of devices: 90 bytes, sha256 eaa9fca93d6c8851...
  $ ota.client update
    21:03:01 INFO    device device-001 runs 0.0.0 on 'stable'; checking for updates
    21:03:01 INFO    update available: 0.0.0 -> 1.0.0 (90 bytes)
    21:03:01 INFO    verified size and sha256
    21:03:01 INFO    installing 1.0.0
    21:03:01 INFO    updated 0.0.0 -> 1.0.0
  => PASS: exit 0, device on 1.0.0

== 3. Normal update
  $ ota.admin publish 1.1.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.1.0.txt --key %TEMP%\ota-demo-1bbhnyc8\keys\signing.key
    published 1.1.0 on 'stable' to 100% of devices: 111 bytes, sha256 cd5bc10e472f6192...
  $ ota.client update
    21:03:02 INFO    device device-001 runs 1.0.0 on 'stable'; checking for updates
    21:03:02 INFO    update available: 1.0.0 -> 1.1.0 (111 bytes)
    21:03:02 INFO    verified size and sha256
    21:03:02 INFO    installing 1.1.0
    21:03:02 INFO    updated 1.0.0 -> 1.1.0
  => PASS: exit 0, device on 1.1.0

== 4. Nothing new: already up to date
  $ ota.client update
    21:03:02 INFO    device device-001 runs 1.1.0 on 'stable'; checking for updates
    21:03:02 INFO    already up to date
  => PASS: exit 0, device on 1.1.0

== 5. Staged rollout at 0% holds a release back
  $ ota.admin publish 1.2.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.2.0.txt --rollout 0 --key %TEMP%\ota-demo-1bbhnyc8\keys\signing.key
    published 1.2.0 on 'stable' to 0% of devices: 130 bytes, sha256 0595768b191c60a1...
  $ ota.client update
    21:03:03 INFO    device device-001 runs 1.1.0 on 'stable'; checking for updates
    21:03:03 INFO    already up to date
  => PASS: exit 0, device on 1.1.0

  $ ota.admin rollout 1.2.0 100
    1.2.0 now offered to 100% of devices
== 6. Install fails right after the swap -> automatic rollback
  $ ota.client update   (OTA_FAULT=after-swap)
    21:03:04 INFO    device device-001 runs 1.1.0 on 'stable'; checking for updates
    21:03:04 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    21:03:04 INFO    verified size and sha256
    21:03:04 INFO    installing 1.2.0
    21:03:04 ERROR   install failed: injected fault at 'after-swap'
    21:03:04 WARNING rolled back: previous app.data restored
    21:03:04 ERROR   update rolled back at stage 'install': injected fault at 'after-swap'
  => PASS: exit 1, device on 1.1.0

== 7. Power loss right after the swap (process killed)
  $ ota.client update   (OTA_FAULT=crash-after-swap)
    21:03:04 INFO    device device-001 runs 1.1.0 on 'stable'; checking for updates
    21:03:04 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    21:03:04 INFO    verified size and sha256
    21:03:04 INFO    installing 1.2.0
    (process exited with code 99; app.data now holds 1.2.0)
  => PASS: exit 99, device on 1.1.0

== 8. Next start recovers (rollback), then installs cleanly
  $ ota.client update
    21:03:04 WARNING previous install of 1.2.0 was interrupted; rolling back to 1.1.0
    21:03:04 WARNING rolled back: previous app.data restored
    21:03:04 ERROR   update rolled back at stage 'recovery': install was interrupted (crash or power loss)
    21:03:04 INFO    device device-001 runs 1.1.0 on 'stable'; checking for updates
    21:03:04 INFO    update available: 1.1.0 -> 1.2.0 (130 bytes)
    21:03:04 INFO    verified size and sha256
    21:03:04 INFO    installing 1.2.0
    21:03:04 INFO    updated 1.1.0 -> 1.2.0
  => PASS: exit 0, device on 1.2.0

== 9. Artifact corrupted on the server -> hash mismatch
  $ ota.admin publish 1.3.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.3.0.txt --key %TEMP%\ota-demo-1bbhnyc8\keys\signing.key
    published 1.3.0 on 'stable' to 100% of devices: 20 bytes, sha256 e9548e5e193f7018...
    (overwrote the stored artifact with same-size, different bytes)
  $ ota.client update
    21:03:05 INFO    device device-001 runs 1.2.0 on 'stable'; checking for updates
    21:03:05 INFO    update available: 1.2.0 -> 1.3.0 (20 bytes)
    21:03:05 ERROR   update failed at stage 'verify': sha256 mismatch: expected e9548e5e193f7018..., got 44142780e285cbc8...
  => PASS: exit 1, device on 1.2.0

== 10. Release signed with someone else's key -> refused
  $ ota.admin keygen --out-dir %TEMP%\ota-demo-1bbhnyc8\attacker
    private key: %TEMP%\ota-demo-1bbhnyc8\attacker\signing.key  (keep secret; never copy it to a device)
    public key:  %TEMP%\ota-demo-1bbhnyc8\attacker\signing.pub  (install this on every device)
  $ ota.admin publish 1.4.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.4.0.txt --key %TEMP%\ota-demo-1bbhnyc8\attacker\signing.key
    published 1.4.0 on 'stable' to 100% of devices: 20 bytes, sha256 becc61817a1560c2...
  $ ota.client update
    21:03:06 INFO    device device-001 runs 1.2.0 on 'stable'; checking for updates
    21:03:06 ERROR   update failed at stage 'verify': manifest signature is invalid; this release was not signed by the publisher
  => PASS: exit 1, device on 1.2.0

== 11. Bad releases revoked -> no longer offered
  $ ota.admin revoke 1.3.0
    1.3.0 revoked: it will no longer be offered or downloadable
  $ ota.admin revoke 1.4.0
    1.4.0 revoked: it will no longer be offered or downloadable
  $ ota.client update
    21:03:07 INFO    device device-001 runs 1.2.0 on 'stable'; checking for updates
    21:03:07 INFO    already up to date
  => PASS: exit 0, device on 1.2.0

== 12. Connection drops mid-download -> resumed, not restarted
  $ ota.admin publish 1.5.0 %TEMP%\ota-demo-1bbhnyc8\files\app-1.5.0.txt --key %TEMP%\ota-demo-1bbhnyc8\keys\signing.key
    published 1.5.0 on 'stable' to 100% of devices: 500020 bytes, sha256 9f4b451d04aab50f...
  $ ota.client update   (OTA_FAULT=download-interrupt)
    21:03:08 INFO    device device-001 runs 1.2.0 on 'stable'; checking for updates
    21:03:08 INFO    update available: 1.2.0 -> 1.5.0 (500020 bytes)
    21:03:08 WARNING download interrupted (injected fault at 'download-interrupt'); retry 1/2 in 0.1s
    21:03:08 INFO    resuming download at byte 65536 of 500020
    21:03:08 INFO    verified size and sha256
    21:03:08 INFO    installing 1.5.0
    21:03:08 INFO    updated 1.2.0 -> 1.5.0
  => PASS: exit 0, device on 1.5.0

== 13. Server reports: every result the devices sent
  $ ota.admin reports
    TIME                       DEVICE      FROM   TO     STATUS       STAGE     ERROR                                                                      
    -------------------------  ----------  -----  -----  -----------  --------  ---------------------------------------------------------------------------
    2026-11-30T15:33:08+00:00  device-001  1.2.0  1.5.0  success                                                                                           
    2026-11-30T15:33:06+00:00  device-001  1.2.0  1.4.0  failed       verify    manifest signature is invalid; this release was not signed by the publisher
    2026-11-30T15:33:05+00:00  device-001  1.2.0  1.3.0  failed       verify    sha256 mismatch: expected e9548e5e193f7018..., got 44142780e285cbc8...     
    2026-11-30T15:33:04+00:00  device-001  1.1.0  1.2.0  success                                                                                           
    2026-11-30T15:33:04+00:00  device-001  1.1.0  1.2.0  rolled_back  recovery  install was interrupted (crash or power loss)                              
    2026-11-30T15:33:04+00:00  device-001  1.1.0  1.2.0  rolled_back  install   injected fault at 'after-swap'                                             
    2026-11-30T15:33:02+00:00  device-001  1.0.0  1.1.0  success                                                                                           
    2026-11-30T15:33:01+00:00  device-001  0.0.0  1.0.0  success

== 14. Server down -> device unchanged
  server stopped
  $ ota.client update
    21:03:08 INFO    device device-001 runs 1.5.0 on 'stable'; checking for updates
    21:03:10 WARNING update check failed (ConnectionError); retry 1/2 in 0.1s
    21:03:13 WARNING update check failed (ConnectionError); retry 2/2 in 0.2s
    21:03:15 ERROR   cannot reach update server at http://127.0.0.1:50485 after 3 attempt(s) (ConnectionError); device unchanged
  => PASS: exit 2, device on 1.5.0

== Summary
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

## pytest (verbose) and coverage

`python -m pytest -v --cov`

```
============================= test session starts =============================
platform win32 -- Python 3.13.1, pytest-9.2.0, pluggy-1.7.0 -- <repo>\.venv\Scripts\python.exe
rootdir: <repo>
configfile: pyproject.toml
testpaths: tests
plugins: cov-7.1.0
collecting ... collected 129 items

tests/test_admin.py::test_keygen_creates_both_keys_and_refuses_to_overwrite PASSED [  0%]
tests/test_admin.py::test_publish_stores_the_file_under_its_own_hash PASSED [  1%]
tests/test_admin.py::test_published_versions_are_immutable PASSED        [  2%]
tests/test_admin.py::test_publish_rejects_bad_input[args0-invalid version] PASSED [  3%]
tests/test_admin.py::test_publish_rejects_bad_input[args1-invalid channel] PASSED [  3%]
tests/test_admin.py::test_publish_rejects_bad_input[args2-between 0 and 100] PASSED [  4%]
tests/test_admin.py::test_publish_rejects_bad_input[args3-file not found] PASSED [  5%]
tests/test_admin.py::test_publish_rejects_bad_input[args4-is empty] PASSED [  6%]
tests/test_admin.py::test_publish_rejects_bad_input[args5-run 'python -m ota.admin keygen'] PASSED [  6%]
tests/test_admin.py::test_rollout_and_revoke PASSED                      [  7%]
tests/test_admin.py::test_listing_commands_print_tables PASSED           [  8%]
tests/test_download.py::test_stream_longer_than_the_signed_size_is_cut_off PASSED [  9%]
tests/test_download.py::test_server_that_ignores_range_restarts_cleanly PASSED [ 10%]
tests/test_download.py::test_wrong_content_range_is_refused PASSED       [ 10%]
tests/test_download.py::test_http_404_is_not_retried PASSED              [ 11%]
tests/test_download.py::test_already_complete_partial_is_not_downloaded_again PASSED [ 12%]
tests/test_download.py::test_non_json_update_response_is_a_protocol_error PASSED [ 13%]
tests/test_end_to_end.py::test_fresh_device_installs_the_newest_release PASSED [ 13%]
tests/test_end_to_end.py::test_update_then_up_to_date PASSED             [ 14%]
tests/test_end_to_end.py::test_channels_and_staged_rollout PASSED        [ 15%]
tests/test_end_to_end.py::test_revoked_release_is_not_installed PASSED   [ 16%]
tests/test_end_to_end.py::test_server_unreachable_changes_nothing PASSED [ 17%]
tests/test_end_to_end.py::test_corrupted_artifact_is_rejected PASSED     [ 17%]
tests/test_end_to_end.py::test_truncated_artifact_is_rejected PASSED     [ 18%]
tests/test_end_to_end.py::test_server_file_bigger_than_signed_size_is_refused PASSED [ 19%]
tests/test_end_to_end.py::test_release_signed_with_the_wrong_key_is_refused PASSED [ 20%]
tests/test_end_to_end.py::test_install_failure_rolls_back[after-backup] PASSED [ 20%]
tests/test_end_to_end.py::test_install_failure_rolls_back[after-swap] PASSED [ 21%]
tests/test_end_to_end.py::test_install_failure_rolls_back[health-check] PASSED [ 22%]
tests/test_end_to_end.py::test_failed_first_install_leaves_no_half_installed_file PASSED [ 23%]
tests/test_end_to_end.py::test_crash_during_install_is_recovered_on_next_start PASSED [ 24%]
tests/test_end_to_end.py::test_dropped_connection_is_resumed_in_the_same_run PASSED [ 24%]
tests/test_end_to_end.py::test_unfinished_download_is_resumed_on_the_next_run PASSED [ 25%]
tests/test_end_to_end.py::test_leftover_download_of_another_release_is_removed PASSED [ 26%]
tests/test_end_to_end.py::test_missing_public_key_is_a_local_error PASSED [ 27%]
tests/test_end_to_end.py::test_corrupt_state_file_is_a_local_error PASSED [ 27%]
tests/test_end_to_end.py::test_status_command PASSED                     [ 28%]
tests/test_offer_validation.py::test_valid_offer_passes PASSED           [ 29%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes0-downgrade protection] PASSED [ 30%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes1-downgrade protection] PASSED [ 31%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes2-version] PASSED [ 31%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes3-channel 'beta'] PASSED [ 32%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes4-outside] PASSED [ 33%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes5-outside] PASSED [ 34%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes6-outside] PASSED [ 34%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes7-outside] PASSED [ 35%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes8-sha256] PASSED [ 36%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes9-unexpected fields] PASSED [ 37%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes10-download_url] PASSED [ 37%]
tests/test_offer_validation.py::test_signed_but_unacceptable_offers_are_refused[changes11-download_url] PASSED [ 38%]
tests/test_offer_validation.py::test_manifest_changed_after_signing_is_refused PASSED [ 39%]
tests/test_offer_validation.py::test_missing_signature_is_refused[None] PASSED [ 40%]
tests/test_offer_validation.py::test_missing_signature_is_refused[] PASSED [ 41%]
tests/test_offer_validation.py::test_missing_signature_is_refused[5] PASSED [ 41%]
tests/test_offer_validation.py::test_missing_manifest_is_refused PASSED  [ 42%]
tests/test_selection.py::test_newest_newer_release_wins_regardless_of_order PASSED [ 43%]
tests/test_selection.py::test_nothing_newer_means_no_update PASSED       [ 44%]
tests/test_selection.py::test_other_channels_are_ignored PASSED          [ 44%]
tests/test_selection.py::test_revoked_releases_are_skipped PASSED        [ 45%]
tests/test_selection.py::test_rollout_zero_reaches_nobody_and_hundred_reaches_everybody PASSED [ 46%]
tests/test_selection.py::test_device_outside_a_partial_rollout_falls_back_to_older_release PASSED [ 47%]
tests/test_selection.py::test_bucket_is_stable_and_in_range PASSED       [ 48%]
tests/test_selection.py::test_raising_a_rollout_only_adds_devices PASSED [ 48%]
tests/test_selection.py::test_rollout_percentage_is_roughly_honoured PASSED [ 49%]
tests/test_server_api.py::test_healthz PASSED                            [ 50%]
tests/test_server_api.py::test_offer_contains_a_signed_manifest PASSED   [ 51%]
tests/test_server_api.py::test_up_to_date_device_gets_no_offer PASSED    [ 51%]
tests/test_server_api.py::test_channels_are_separate PASSED              [ 52%]
tests/test_server_api.py::test_revoked_release_is_not_offered PASSED     [ 53%]
tests/test_server_api.py::test_update_check_records_the_device PASSED    [ 54%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params0] PASSED [ 55%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params1] PASSED [ 55%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params2] PASSED [ 56%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params3] PASSED [ 57%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params4] PASSED [ 58%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params5] PASSED [ 58%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params6] PASSED [ 59%]
tests/test_server_api.py::test_bad_update_checks_get_a_json_400[params7] PASSED [ 60%]
tests/test_server_api.py::test_artifact_download PASSED                  [ 61%]
tests/test_server_api.py::test_artifact_range_request_for_resume PASSED  [ 62%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[0000000000000000000000000000000000000000000000000000000000000000] PASSED [ 62%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[not-a-hash] PASSED [ 63%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA] PASSED [ 64%]
tests/test_server_api.py::test_unknown_or_malformed_artifact_is_404[..%2f..%2fota.db] PASSED [ 65%]
tests/test_server_api.py::test_revoked_artifact_cannot_be_downloaded PASSED [ 65%]
tests/test_server_api.py::test_relative_data_dir_serves_artifacts PASSED [ 66%]
tests/test_server_api.py::test_report_is_stored PASSED                   [ 67%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body0] PASSED  [ 68%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body1] PASSED  [ 68%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body2] PASSED  [ 69%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body3] PASSED  [ 70%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body4] PASSED  [ 71%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body5] PASSED  [ 72%]
tests/test_server_api.py::test_bad_reports_get_a_json_400[body6] PASSED  [ 72%]
tests/test_server_api.py::test_report_that_is_not_json_is_rejected PASSED [ 73%]
tests/test_server_api.py::test_unknown_route_and_wrong_method_return_json PASSED [ 74%]
tests/test_signing.py::test_signature_round_trip PASSED                  [ 75%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change0] PASSED [ 75%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change1] PASSED [ 76%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change2] PASSED [ 77%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change3] PASSED [ 78%]
tests/test_signing.py::test_any_change_to_the_manifest_breaks_the_signature[change4] PASSED [ 79%]
tests/test_signing.py::test_signature_from_another_key_is_rejected PASSED [ 79%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[] PASSED [ 80%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[not base64 !!] PASSED [ 81%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[dG9vIHNob3J0] PASSED [ 82%]
tests/test_signing.py::test_garbage_signatures_are_rejected_not_crashing[AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA==] PASSED [ 82%]
tests/test_signing.py::test_canonical_bytes_do_not_depend_on_key_order PASSED [ 83%]
tests/test_signing.py::test_loading_the_wrong_kind_of_key_fails PASSED   [ 84%]
tests/test_versions.py::test_parse_valid[0.0.0-expected0] PASSED         [ 85%]
tests/test_versions.py::test_parse_valid[1.4.2-expected1] PASSED         [ 86%]
tests/test_versions.py::test_parse_valid[10.20.30-expected2] PASSED      [ 86%]
tests/test_versions.py::test_parse_rejects_bad_strings[] PASSED          [ 87%]
tests/test_versions.py::test_parse_rejects_bad_strings[1] PASSED         [ 88%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2] PASSED       [ 89%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.3.4] PASSED   [ 89%]
tests/test_versions.py::test_parse_rejects_bad_strings[v1.2.3] PASSED    [ 90%]
tests/test_versions.py::test_parse_rejects_bad_strings[01.2.3] PASSED    [ 91%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.02.3] PASSED    [ 92%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.x] PASSED     [ 93%]
tests/test_versions.py::test_parse_rejects_bad_strings[ 1.2.3] PASSED    [ 93%]
tests/test_versions.py::test_parse_rejects_bad_strings[1.2.3\n] PASSED   [ 94%]
tests/test_versions.py::test_parse_rejects_bad_strings[-1.2.3] PASSED    [ 95%]
tests/test_versions.py::test_non_strings_are_invalid[None] PASSED        [ 96%]
tests/test_versions.py::test_non_strings_are_invalid[123] PASSED         [ 96%]
tests/test_versions.py::test_non_strings_are_invalid[1.2] PASSED         [ 97%]
tests/test_versions.py::test_non_strings_are_invalid[value3] PASSED      [ 98%]
tests/test_versions.py::test_versions_compare_as_numbers_not_text PASSED [ 99%]
tests/test_versions.py::test_same_or_older_is_not_newer PASSED           [100%]

=============================== tests coverage ================================
_______________ coverage: platform win32, python 3.13.1-final-0 _______________

Name                      Stmts   Miss Branch BrPart  Cover   Missing
---------------------------------------------------------------------
ota\__init__.py               1      0      0      0   100%
ota\admin.py                133      3     24      1    97%   119-120, 250
ota\client\__init__.py        0      0      0      0   100%
ota\client\__main__.py        2      2      0      0     0%   1-3
ota\client\api.py           115     15     40      8    85%   70, 80, 86, 102-104, 134-135, 137, 163, 171-173, 175-176
ota\client\cli.py            92      8     10      2    90%   92-94, 112, 114, 144-146
ota\client\errors.py         22      0      2      0   100%
ota\client\faults.py         18      1      6      1    92%   34
ota\client\installer.py      38      3     10      3    88%   52, 54, 63
ota\client\state.py          28      1      4      1    94%   42
ota\client\updater.py       176      5     42      5    95%   91-92, 176, 229, 242, 276->287
ota\fileutil.py              22      0      2      0   100%
ota\server\__init__.py        2      0      0      0   100%
ota\server\__main__.py        2      2      0      0     0%   1-3
ota\server\app.py            89     11     22      1    89%   97-98, 152-169
ota\server\selection.py      13      0      0      0   100%
ota\server\store.py          88      3      4      1    96%   144-145, 224
ota\signing.py               42      2      4      2    91%   59, 66
ota\validation.py             8      0      0      0   100%
ota\versions.py              21      0      4      0   100%
---------------------------------------------------------------------
TOTAL                       912     56    174     25    93%
============================ 129 passed in 22.45s =============================
```

## Lint

`ruff check .` and `ruff format --check .`

```
All checks passed!
32 files already formatted
```

## Fresh copy on another interpreter

To check "runs on another laptop using only the written instructions": the submission files
only (no `.venv`, `var/`, `keys/`, `device/` or caches) were copied into an empty folder, and the
README was followed step by step using **Python 3.12.6** (the code was written on 3.13.1).

```
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt      -> exit 0
python -m pytest -q                                -> 129 passed in 23.00s
python scripts/demo.py                             -> 12/12 scenarios passed
```

README section 3.1 (manual, two terminals), in the same fresh copy:

```
python -m ota.admin keygen
python -m ota.admin publish 1.0.0 samples/app-1.0.0.txt --notes "first release"
python -m ota.server                               (terminal 1)

python -m ota.client update                        -> updated 0.0.0 -> 1.0.0, exit 0
python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --notes "night mode"
python -m ota.client update                        -> updated 1.0.0 -> 1.1.0, exit 0
python -m ota.client update                        -> already up to date, exit 0
python -m ota.client status                        -> version 1.1.0, previous 1.0.0, pending null
python -m ota.admin publish 1.2.0 samples/app-1.2.0.txt
OTA_FAULT=health-check  python -m ota.client update -> rolled back at stage 'install', exit 1
python -m ota.admin reports
  2026-11-30T15:38:27+00:00  device-001  1.1.0  1.2.0  rolled_back  install  injected fault at 'health-check'
  2026-11-30T15:38:25+00:00  device-001  1.0.0  1.1.0  success
  2026-11-30T15:38:25+00:00  device-001  0.0.0  1.0.0  success
```

Not yet observed: macOS and Linux. The included GitHub Actions workflow
(`.github/workflows/ci.yml`) runs lint, tests and the demo on Windows, macOS and Linux with
Python 3.10 and 3.13 on the first push. All pinned dependency versions were confirmed to have
Python 3.10 builds on PyPI.