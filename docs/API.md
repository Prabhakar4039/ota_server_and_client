# HTTP API

Base URL: `http://127.0.0.1:8000` by default. Every response is JSON except artifact downloads.
Every error looks like this:

```json
{"error": "bad_request", "message": "current_version must look like 1.0.0"}
```

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthz` | Liveness check |
| GET | `/v1/updates` | Ask whether a newer release exists |
| GET | `/v1/artifacts/<sha256>` | Download an update file (supports Range) |
| POST | `/v1/reports` | Report the result of an update attempt |

Releases are created and changed only with the admin CLI (`python -m ota.admin`). The server
exposes no write access to releases.

---

## GET /healthz

```
curl http://127.0.0.1:8000/healthz
```

```json
{"status": "ok"}
```

---

## GET /v1/updates

| Query parameter | Required | Format |
|---|---|---|
| `device_id` | yes | 1-64 characters: letters, digits, `.` `_` `-` |
| `current_version` | yes | `MAJOR.MINOR.PATCH`; a fresh device sends `0.0.0` |
| `channel` | no (default `stable`) | lowercase letters, digits, `-` |

The check also records the device's last check-in (shown by `python -m ota.admin devices`).

```
curl "http://127.0.0.1:8000/v1/updates?device_id=device-001&current_version=1.0.0"
```

**Update available: 200**

```json
{
  "update_available": true,
  "manifest": {
    "channel": "stable",
    "sha256": "cd5bc10e472f619273e9d35611d6cd696c0b0d64c6ce25ff0040a41dfa63c6ce",
    "size": 111,
    "version": "1.1.0"
  },
  "signature": "<base64 Ed25519 signature of the manifest>",
  "download_url": "/v1/artifacts/cd5bc10e472f619273e9d35611d6cd696c0b0d64c6ce25ff0040a41dfa63c6ce"
}
```

The signature covers the manifest encoded as JSON with sorted keys and no spaces
(`ota/signing.py::canonical_bytes`). Clients must verify it with the publisher's public key
before trusting any field.

**Up to date: 200**

```json
{"update_available": false}
```

**Bad input: 400**, for example a missing `device_id` or `current_version=1.0`.

How the release is chosen: same channel, not revoked, strictly newer, device inside the
rollout percentage, highest version wins. See [DESIGN.md](DESIGN.md#6-server-side-decisions).

---

## GET /v1/artifacts/&lt;sha256&gt;

Returns the raw bytes (`application/octet-stream`). Supports `Range` requests, which the
client uses to resume an interrupted download.

```
curl -o update.bin http://127.0.0.1:8000/v1/artifacts/cd5bc10e...c6ce
curl -H "Range: bytes=64-" http://127.0.0.1:8000/v1/artifacts/cd5bc10e...c6ce   # 206 Partial Content
```

| Status | When |
|---|---|
| 200 | Whole file |
| 206 | Range request; `Content-Range: bytes 64-110/111` |
| 404 | Name is not 64 lowercase hex characters, no such artifact, or the release was revoked |
| 416 | Range starts past the end of the file |

---

## POST /v1/reports

```
curl -X POST http://127.0.0.1:8000/v1/reports -H "Content-Type: application/json" ^
     -d "{\"device_id\":\"device-001\",\"from_version\":\"1.0.0\",\"to_version\":\"1.1.0\",\"status\":\"success\"}"
```

(On macOS or Linux, replace `^` with `\` and use single quotes around the JSON.)

| Field | Required | Format |
|---|---|---|
| `device_id` | yes | as above |
| `from_version`, `to_version` | yes | `MAJOR.MINOR.PATCH` |
| `status` | yes | `success`, `failed` or `rolled_back` |
| `stage` | no | where it failed: `check`, `precheck`, `download`, `verify`, `install`, `recovery` (max 50 chars stored) |
| `error` | no | error message (max 1000 chars stored) |

**201**

```json
{"saved": true}
```

**400** when the body is not a JSON object or a field is invalid. **413** when the body is
over 64 KB.
