# HTTP API

Base URL: `http://127.0.0.1:8000` by default. Every response is JSON, except artifact
downloads and `204 No Content`. Every error looks like this:

```json
{"error": "bad_request", "message": "current_version must look like MAJOR.MINOR.PATCH, e.g. 1.0.0"}
```

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/healthz` | none | Liveness check |
| GET | `/device/next` | device | Is there a newer release for me? |
| GET | `/artifacts/<sha256>` | device | Download an update file (supports Range) |
| POST | `/device/status` | device | Report the result of an update attempt |
| POST | `/releases` | admin | Register a release whose artifact is already stored |
| GET | `/releases` | admin | List releases |
| PATCH | `/releases/<id>` | admin | Change rollout percentage or revoke |
| GET | `/devices` | admin | List devices and the version each one reported |
| GET | `/reports` | admin | List status reports |

## Authentication

Every request except `/healthz` sends `Authorization: Bearer <token>`.

- **Device tokens.** On first start the server seeds three devices and writes each one's
  credential to `var/credentials/<device_id>.json`. `python -m ota.admin provision` copies one
  into a device folder. The database stores only the SHA-256 of each token.
- **Admin token.** Written once to `var/credentials/admin.token`.
- Missing, malformed or unknown token, or the wrong kind of token (a device token on an admin
  route, or the other way round): **401** with `WWW-Authenticate: Bearer realm="ota"`.
- **Ownership.** The `device_id` in a device request must be the device the token belongs to;
  otherwise **403**. A device can never check for, download as, or report for another device.
- The request log records method, path, status and the authenticated device id. It never
  records headers or bodies, so credentials never reach the log.

## Status codes used

| Code | Meaning |
|---|---|
| 200 | OK |
| 201 | Created: a release was registered, or a new report was stored |
| 204 | No update available |
| 206 | Partial content: an artifact Range request |
| 400 | Malformed request: bad JSON, bad field, bad version, bad rollout |
| 401 | Missing or invalid token |
| 403 | Token is valid but belongs to a different device |
| 404 | No such release or artifact (or not available to this device's tenant/model) |
| 405 | Method not allowed |
| 409 | Duplicate: this tenant/model already has a release with this version |
| 413 | Request body over 64 KB |
| 416 | Range starts past the end of the artifact |
| 422 | Release refers to an artifact that is not stored, or does not match its sha256/size |

---

## GET /device/next

| Query parameter | Format |
|---|---|
| `device_id` | must be the token's own device (otherwise 403) |
| `current_version` | `MAJOR.MINOR.PATCH`; a fresh device sends `0.0.0` |

```
curl -H "Authorization: Bearer <device-001 token>" \
     "http://127.0.0.1:8000/device/next?device_id=device-001&current_version=1.0.0"
```

**200** when there is a newer release:

```json
{
  "release_id": 2,
  "manifest": {
    "hardware_model": "thermo-v1",
    "sha256": "cd5bc10e472f619273e9d35611d6cd696c0b0d64c6ce25ff0040a41dfa63c6ce",
    "size": 111,
    "tenant": "acme",
    "version": "1.1.0"
  },
  "signature": "<base64 Ed25519 signature of the manifest>",
  "download_url": "/artifacts/cd5bc10e472f619273e9d35611d6cd696c0b0d64c6ce25ff0040a41dfa63c6ce"
}
```

**204** with an empty body when there is nothing newer.

A release is offered only when **all** of these hold: its tenant and hardware model equal the
device's (taken from the device record on the server, not from the request), it is not
revoked, it is strictly newer than `current_version`, and the device falls inside its rollout
percentage. The highest such version wins. The call also records `current_version` and
`last_seen` on the device.

The signature covers the manifest encoded as JSON with sorted keys and no spaces
(`ota/signing.py::canonical_bytes`). The client verifies it with the publisher's public key
and checks that `tenant` and `hardware_model` are its own before trusting any field.

---

## GET /artifacts/&lt;sha256&gt;

Returns the raw bytes (`application/octet-stream`). Supports `Range` requests, which the client
uses to resume an interrupted download.

| Status | When |
|---|---|
| 200 | Whole file |
| 206 | Range request; `Content-Range: bytes 64-110/111` |
| 401 | No valid device token |
| 404 | Not 64 lowercase hex characters, no such artifact, release revoked, or the artifact belongs to another tenant/model |
| 416 | Range starts past the end |

---

## POST /device/status

```json
{
  "report_id": "6f1c0a8e9b2d4c51a3e7f0b9d8c2a6e4",
  "device_id": "device-001",
  "from_version": "1.0.0",
  "to_version": "1.1.0",
  "installed_version": "1.1.0",
  "status": "success",
  "stage": "",
  "error": ""
}
```

| Field | Format |
|---|---|
| `report_id` | 32 lowercase hex characters (the client uses `uuid4().hex`) |
| `device_id` | must be the token's own device (otherwise 403) |
| `from_version`, `to_version`, `installed_version` | `MAJOR.MINOR.PATCH`; `installed_version` is what the device runs after the attempt |
| `status` | `success`, `failed` or `rolled_back` |
| `stage` | optional: `check`, `precheck`, `download`, `verify`, `health`, `install`, `recovery` (max 50 chars stored) |
| `error` | optional message (max 1000 chars stored) |

| Status | Body | When |
|---|---|---|
| 201 | `{"saved": true}` | New report stored; the device record's version and last status updated |
| 200 | `{"saved": false, "duplicate": true}` | This `report_id` was already received; nothing changed |
| 400 / 401 / 403 | error | As above |

Because a repeated `report_id` changes nothing, the client can safely resend a report it is
unsure about. Its queue in `state.json` relies on this.

---

## POST /releases (admin)

The artifact must already be in the artifact store (`<data-dir>/artifacts/<sha256>`).
`python -m ota.admin publish` copies it there first (a local step on the server machine), then
calls this endpoint.

```json
{
  "tenant": "acme",
  "hardware_model": "thermo-v1",
  "version": "1.1.0",
  "sha256": "cd5bc10e…c6ce",
  "size": 111,
  "signature": "<base64 Ed25519 signature of {hardware_model, sha256, size, tenant, version}>",
  "rollout": 100,
  "notes": "night mode"
}
```

| Field | Required | Format |
|---|---|---|
| `tenant` | yes | 1–32 of lowercase letters, digits, `-` |
| `hardware_model` | yes | 1–48 of letters, digits, `.` `_` `-` |
| `version` | yes | `MAJOR.MINOR.PATCH` |
| `sha256`, `size` | yes | must match the stored artifact exactly |
| `signature` | yes | base64 of a 64-byte Ed25519 signature |
| `rollout` | no (100) | integer 0–100 |
| `notes` | no | string, at most 500 characters |

| Status | When |
|---|---|
| 201 | Registered. Body is the release; `Location: /releases/<id>` |
| 400 | Any field invalid |
| 401 | No valid admin token |
| 409 | `tenant` + `hardware_model` + `version` already exists (versions are immutable) |
| 422 | Artifact not stored (`artifact_missing`), or it does not match `sha256`/`size` (`artifact_mismatch`) |

The server does not verify the signature itself: devices do. That way even a compromised
server cannot get a device to accept a release the publisher did not sign.

## GET /releases (admin)

Optional filters `?tenant=acme&hardware_model=thermo-v1`. Returns a list of releases:
`id, tenant, hardware_model, version, sha256, size, manifest, signature, rollout, revoked,
notes, created_at`.

## PATCH /releases/&lt;id&gt; (admin)

Body: `{"rollout": 25}`, `{"revoked": true}`, or both. Any other key → 400. Unknown id → 404.
Returns the updated release.

## GET /devices (admin)

```json
[{"device_id": "device-001", "tenant": "acme", "hardware_model": "thermo-v1",
  "current_version": "1.1.0", "last_status": "success", "last_seen": "2026-11-30T21:07:32+00:00"}]
```

Token hashes are never returned.

## GET /reports (admin)

Optional `?device_id=device-001&limit=50` (1–500). Newest first.
