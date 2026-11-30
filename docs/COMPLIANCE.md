# Requirement compliance

Each assignment requirement, how this project meets it, and the evidence. Test names are in
`tests/`; demo steps refer to `python scripts/demo.py` (transcript in
[TEST_RESULTS.md](TEST_RESULTS.md)).

## A. Server

| Requirement | How it is met | Evidence |
|---|---|---|
| Local HTTP server | Flask, `python -m ota.server` on 127.0.0.1:8000 | every API test; demo |
| Persistent storage | SQLite (`var/ota.db`): settings, devices, releases, reports | `test_persistence.py::test_everything_survives_a_server_restart` |
| Device records with tenant and hardware model | `devices(device_id, tenant, hardware_model, token_hash, current_version, last_status, last_seen)` | `test_three_devices_are_seeded_each_with_its_own_credential` |
| Separate credentials per device | 256-bit random token per device; only SHA-256 stored; plaintext written once to `var/credentials/<id>.json` | same test; `test_another_devices_token_is_refused` |
| Three seeded devices | Seeded on first start: device-001 acme/thermo-v1, device-002 acme/thermo-v2, device-003 globex/thermo-v1 | `test_three_devices_are_seeded…`, `test_seeding_happens_only_once`; demo step 1 |
| At least two release versions | Any number per tenant/model; demo publishes 1.0.0 to 1.7.0 | demo steps 2–3 |
| `GET /healthz` | 200 `{"status": "ok"}`, no auth | `test_healthz_needs_no_auth` |
| `POST /releases` | Admin-authenticated; 201 + `Location`; registers an artifact a local command already stored | `test_create_release`, `test_publish_stores_the_artifact_then_registers_it_over_http` |
| `GET /device/next` | Device-authenticated; 200 signed offer or **204** when nothing is newer | `test_offer_contains_a_signed_manifest`, `test_no_update_is_204_with_an_empty_body` |
| `POST /device/status` | Device-authenticated; 201 stored, 200 duplicate; updates the device's version and status in one transaction | `test_status_report_is_stored_and_updates_the_device`, `test_a_repeated_report_is_stored_once` |
| Artifact download endpoint | `GET /artifacts/<sha256>`, device-authenticated, Range supported, limited to the device's tenant/model | `test_artifact_download_and_range_request`, `test_devices_of_other_tenants_or_models_cannot_download_it` |
| Administrator HTTP authentication | Admin token on `POST/GET /releases`, `PATCH /releases/<id>`, `GET /devices`, `GET /reports`; 401 + `WWW-Authenticate` otherwise | `test_admin_routes_need_the_admin_token` (5 routes × 3 bad tokens) |
| Device ownership verification | Token → device; the request's `device_id` must match, else 403 | `test_device_cannot_check_updates_as_another_device`, `test_device_cannot_report_as_another_device`; demo step 6 |
| Device routes reject bad credentials | No, wrong, admin or unprefixed token → 401 | `test_device_routes_need_a_device_token` (3 routes × 4 cases) |
| Reject duplicate releases | 409 for the same tenant + model + version | `test_duplicate_release_is_409_but_other_targets_may_reuse_the_version`, `test_published_versions_are_immutable` |
| Version validation | Strict MAJOR.MINOR.PATCH, numeric comparison | `test_versions.py`; `test_invalid_release_is_400`; `test_bad_update_checks_are_400` |
| Rollout percentage validation | Integer 0–100 (bools and floats rejected) on create and PATCH | `test_invalid_release_is_400`, `test_invalid_patch_is_400` |
| Deterministic rollout | `sha256(device_id:version) mod 100 < rollout` | `test_bucket_is_deterministic_and_in_range`, `test_raising_a_rollout_only_adds_devices` |
| Tenant/model-based selection | Release offered only if tenant **and** model match the device record | `test_tenant_and_model_must_both_match`, `test_releases_are_matched_on_tenant_and_model`, `test_devices_only_get_releases_for_their_own_tenant_and_model`; demo step 5 |
| Malformed request handling | JSON 400 for bad fields or bodies, 404/405 JSON, 413 over 64 KB, 422 artifact problems; a valid request succeeds immediately after a malformed request | `test_invalid_release_is_400`, `test_bad_reports_are_400`, `test_server_handles_valid_request_after_malformed_request`, `test_oversized_body_is_413`, `test_unknown_route_and_wrong_method_return_json` |
| Request and error logging without credentials | Logs method/path/status/actor and structured API error code/message; unexpected errors log a safe exception type and return a generic JSON 500. Authorization headers, request bodies and exception details are never logged | `test_credentials_never_appear_in_the_request_log`, `test_unexpected_server_error_is_logged_without_leaking_exception_details` |

## B. Client

| Requirement | How it is met | Evidence |
|---|---|---|
| Command-line device client | `python -m ota.client update / status`, documented exit codes | all end-to-end tests |
| Device credentials | `identity.json` (id, tenant, model, token) sent as a Bearer token | `test_wrong_token_is_rejected_and_nothing_changes`, `test_unprovisioned_device_is_a_local_error` |
| Update check | `GET /device/next`, handles 200 / 204 / 401 / 403 | `test_update_check_sends_the_token_and_understands_204`, `test_credential_rejections_are_auth_errors` |
| Staging download | `staging/<sha256>.part`, never into `app.data` | `test_unfinished_download_is_resumed_on_the_next_run` |
| SHA-256 and file-size verification | Against the signed manifest; `Content-Length` checked too | `test_corrupted_artifact_is_rejected`, `test_truncated_artifact_is_rejected`, `test_server_file_bigger_than_signed_size_is_refused` |
| Manifest signature verification | Ed25519 over tenant, model, version, sha256, size | `test_release_signed_with_the_wrong_key_is_refused`, `test_offer_validation.py` |
| Simulated health check **before activation** | `check_candidate()` on the staged file; failure means the app is never touched | `test_broken_build_is_rejected_before_activation`, `test_injected_health_check_failure_never_activates`, `test_health.py`; demo step 11 |
| Atomic replacement | `os.replace` of the staged file over `app.data` | `test_activation_failure_rolls_back` |
| Backup of the previous version | `app.data.prev` written atomically before the swap | same |
| Rollback on activation failure | Restore `.prev`; post-swap verify still guarded | `test_activation_failure_rolls_back[after-backup / after-swap]` |
| Failed first installation cleanup | No old version → partial new file removed | `test_failed_first_install_leaves_no_half_installed_file` |
| Interruption recovery | `state.json` journal; roll back on next start | `test_crash_during_activation_is_recovered_on_next_start` (real subprocess killed) |
| Truncated / corrupted download handling | Non-resumable error, partial file deleted | see the SHA-256 row |
| Network timeout and bounded retries | Timeout per request; `--retries` attempts with exponential backoff | `test_server_unreachable_changes_nothing` |
| Prevent downgrade / reinstallation | Only strictly newer versions accepted | `test_signed_but_unacceptable_offers_are_refused[downgrade]` |
| Keep the local version after success | `state.json` commit with `version` and `previous_version` | `test_update_then_up_to_date` |
| **Retry failed status reporting** | Report queued in `state.json` outbox in the same atomic write as the result; resent oldest-first each run; `report_id` makes resends idempotent | `test_failed_report_is_queued_and_sent_on_the_next_run`, `test_report_made_while_the_server_is_down_is_delivered_later`; demo step 16 |

## C. Testing and documentation

| Requirement | Evidence |
|---|---|
| Automated, unit and real-HTTP integration tests | 237 tests were recorded in the previous run; three additional regression tests cover malformed-then-valid requests, rollout membership across a real process restart, and safe handling/logging of unexpected server errors. Run `python -m pytest -v --cov` to verify the current suite (240 expected). |
| Isolated test directories | Every test uses its own `tmp_path` (server data, keys, credentials, device folders) |
| Rollout at 0%, 25%, 100% and stable membership after restart | `test_rollout_share_at_0_25_and_100_percent`; `test_rollout_membership_is_unchanged_after_a_real_server_restart` compares the 25% cohort for 2,000 numeric-style and alphabetic IDs across two server processes |
| At least 1,000 IDs including alphabetic | 2,000 ids: 1,000 numeric-style and 1,000 purely alphabetic (`aaa`…`jjj`); `test_id_population_has_1000_plus_ids_including_alphabetic_ones` |
| Wrong tenant / model tests | `test_tenant_and_model_must_both_match`, `test_releases_are_matched_on_tenant_and_model`, `test_wrong_tenant_or_model_release_is_never_installed`, `test_devices_of_other_tenants_or_models_cannot_download_it` |
| Credential and ownership tests | `test_admin_routes_need_the_admin_token`, `test_device_routes_need_a_device_token`, `test_device_cannot_*_as_another_device`, `test_another_devices_token_is_refused`, `test_wrong_admin_token_is_refused` |
| Download failure tests | `test_download.py`; truncated, corrupted, oversized and interrupted tests in `test_end_to_end.py` |
| Installation and rollback tests | `test_activation_failure_rolls_back`, `test_failed_first_install…`, `test_crash_during_activation…` |
| Server restart persistence | `test_everything_survives_a_server_restart` (real process stop/start; devices, versions, releases, reports compared before and after); demo step 18 |
| README, design note, test results, debugging log, known limitations | `README.md`, `docs/DESIGN.md`, `docs/TEST_RESULTS.md`, `docs/DEBUG_LOG.md`, README §8 |

## Assumptions

The written assignment brief explicitly specifies the required endpoint paths and the principal
HTTP status codes. This implementation uses those prescribed paths (`/healthz`, `/releases`,
`/device/next` and `/device/status`) and status semantics. JSON field names are implementation
choices only where the brief does not prescribe an exact field name. Tenant/hardware-model
matching, the three seeded devices, per-device credentials, report retry and the additional test
cases are implemented to satisfy the corresponding assignment requirements and review checks.
Where the brief does not specify a status for an additional situation, standard HTTP semantics are used:

| Situation | Code |
|---|---|
| Created | 201 |
| No update | 204 |
| Malformed | 400 |
| Unauthenticated | 401 |
| Wrong owner | 403 |
| Unknown | 404 |
| Duplicate | 409 |
| Unstored or mismatched artifact | 422 |

Release fields are `tenant`, `hardware_model`, `version`, `sha256`, `size`, `signature`,
`rollout` and `notes`. Renaming any of them would be a change local to `ota/server/app.py`
and the matching client and tests.
