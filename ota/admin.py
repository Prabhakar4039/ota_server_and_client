"""Admin command line. Everything except keygen, provision and the artifact copy goes through
the server's HTTP API with the admin token.

    python -m ota.admin keygen
    python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --tenant acme --model thermo-v1
    python -m ota.admin releases
    python -m ota.admin rollout 1.1.0 25 --tenant acme --model thermo-v1
    python -m ota.admin revoke 1.1.0 --tenant acme --model thermo-v1
    python -m ota.admin devices
    python -m ota.admin reports --device device-001
    python -m ota.admin provision device-001 device

`publish` is two steps: (1) the file is copied into the server's artifact store, a local file
operation on the server machine, and (2) the release is registered with POST /releases.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

import requests

from ota.fileutil import sha256_file, write_secret
from ota.signing import generate_keypair, load_private_key, sign_manifest
from ota.validation import DEVICE_ID_RE, MODEL_RE, TENANT_RE, matches
from ota.versions import is_valid_version

DEFAULT_KEY_DIR = Path("keys")
PRIVATE_KEY_NAME = "signing.key"
PUBLIC_KEY_NAME = "signing.pub"


class AdminError(Exception):
    pass


class ServerApi:
    """Thin HTTP client for the admin endpoints."""

    def __init__(self, base_url: str, token: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"

    def call(self, method: str, path: str, *, expect: int = 200, **kwargs) -> object:
        try:
            resp = self.session.request(method, self.base_url + path, timeout=self.timeout, **kwargs)
        except (requests.ConnectionError, requests.Timeout):
            raise AdminError(
                f"cannot reach the server at {self.base_url}; start it with: python -m ota.server"
            ) from None
        if resp.status_code == expect:
            return resp.json() if resp.content else None
        try:
            message = resp.json().get("message", resp.text)
        except ValueError:
            message = resp.text
        raise AdminError(f"server answered HTTP {resp.status_code}: {message}")


def _admin_token(args: argparse.Namespace) -> str:
    if args.admin_token:
        return args.admin_token
    path = args.data_dir / "credentials" / "admin.token"
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise AdminError(
            f"no admin token: {path} does not exist. The server creates it on its first start; "
            "or pass --admin-token / set OTA_ADMIN_TOKEN"
        ) from None


def _api(args: argparse.Namespace) -> ServerApi:
    return ServerApi(args.server, _admin_token(args))


def _check_target(tenant: str, model: str) -> None:
    if not matches(TENANT_RE, tenant):
        raise AdminError(f"invalid tenant {tenant!r}: lowercase letters, digits or -")
    if not matches(MODEL_RE, model):
        raise AdminError(f"invalid hardware model {model!r}: letters, digits, . _ -")


def _check_rollout(percent: int) -> None:
    if not 0 <= percent <= 100:
        raise AdminError("rollout must be between 0 and 100")


def _find_release(api: ServerApi, version: str, tenant: str, model: str) -> dict:
    releases = api.call("GET", "/releases", params={"tenant": tenant, "hardware_model": model})
    for release in releases:
        if release["version"] == version:
            return release
    raise AdminError(f"no release {version} for {tenant}/{model}")


def store_artifact(source: Path, artifact_dir: Path) -> tuple[str, int]:
    """Copy a file into the content-addressed artifact store. Returns (sha256, size).

    The copy is hashed, not the source, so the stored bytes are exactly what gets signed even
    if the source file changes while we work.
    """
    artifact_dir.mkdir(parents=True, exist_ok=True)
    tmp = artifact_dir / f".incoming-{os.getpid()}"
    shutil.copyfile(source, tmp)
    sha256 = sha256_file(tmp)
    size = tmp.stat().st_size
    os.replace(tmp, artifact_dir / sha256)
    return sha256, size


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    if not rows:
        print("(none)")
        return
    text_rows = [[str(cell) for cell in row] for row in rows]
    widths = [max(len(cell) for cell in column) for column in zip(headers, *text_rows, strict=True)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True)).rstrip())
    print("  ".join("-" * w for w in widths))
    for row in text_rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip())


# commands -------------------------------------------------------------------------------


def cmd_keygen(args: argparse.Namespace) -> None:
    private_path = args.out_dir / PRIVATE_KEY_NAME
    public_path = args.out_dir / PUBLIC_KEY_NAME
    if private_path.exists() and not args.force:
        raise AdminError(
            f"{private_path} already exists. A new key would make every device reject future "
            "updates until it gets the new public key. Use --force if that is really intended."
        )
    generate_keypair(private_path, public_path)
    print(f"private key: {private_path}  (keep secret; never copy it to a device)")
    print(f"public key:  {public_path}  (install this on every device)")


def cmd_publish(args: argparse.Namespace) -> None:
    if not is_valid_version(args.version):
        raise AdminError(f"invalid version {args.version!r}: expected MAJOR.MINOR.PATCH")
    _check_target(args.tenant, args.model)
    _check_rollout(args.rollout)
    source = Path(args.file)
    if not source.is_file():
        raise AdminError(f"file not found: {source}")
    if source.stat().st_size == 0:
        raise AdminError(f"{source} is empty")
    api = _api(args)
    try:
        private_key = load_private_key(args.key)
    except FileNotFoundError:
        raise AdminError(f"signing key {args.key} not found; run 'python -m ota.admin keygen'") from None

    # Step 1, local: put the file in the server's artifact store.
    sha256, size = store_artifact(source, args.data_dir / "artifacts")
    # Step 2, HTTP: sign the manifest and register the release.
    manifest = {
        "hardware_model": args.model,
        "sha256": sha256,
        "size": size,
        "tenant": args.tenant,
        "version": args.version,
    }
    body = {**manifest, "rollout": args.rollout, "notes": args.notes, "signature": sign_manifest(manifest, private_key)}
    release = api.call("POST", "/releases", json=body, expect=201)
    print(
        f"published {args.version} for {args.tenant}/{args.model} to {args.rollout}% of devices "
        f"(release id {release['id']}): {size} bytes, sha256 {sha256[:16]}..."
    )


def cmd_releases(args: argparse.Namespace) -> None:
    params = {k: v for k, v in (("tenant", args.tenant), ("hardware_model", args.model)) if v}
    releases = _api(args).call("GET", "/releases", params=params)
    _print_table(
        ["ID", "TENANT", "MODEL", "VERSION", "ROLLOUT", "STATUS", "SIZE", "SHA256", "NOTES"],
        [
            [
                r["id"],
                r["tenant"],
                r["hardware_model"],
                r["version"],
                f"{r['rollout']}%",
                "revoked" if r["revoked"] else "active",
                r["size"],
                r["sha256"][:12],
                r["notes"],
            ]
            for r in releases
        ],
    )


def cmd_rollout(args: argparse.Namespace) -> None:
    _check_rollout(args.percent)
    api = _api(args)
    release = _find_release(api, args.version, args.tenant, args.model)
    api.call("PATCH", f"/releases/{release['id']}", json={"rollout": args.percent})
    print(f"{args.version} for {args.tenant}/{args.model} now offered to {args.percent}% of devices")


def cmd_revoke(args: argparse.Namespace) -> None:
    api = _api(args)
    release = _find_release(api, args.version, args.tenant, args.model)
    api.call("PATCH", f"/releases/{release['id']}", json={"revoked": True})
    print(f"{args.version} for {args.tenant}/{args.model} revoked: no longer offered or downloadable")


def cmd_devices(args: argparse.Namespace) -> None:
    devices = _api(args).call("GET", "/devices")
    _print_table(
        ["DEVICE", "TENANT", "MODEL", "VERSION", "LAST STATUS", "LAST SEEN"],
        [
            [
                d["device_id"],
                d["tenant"],
                d["hardware_model"],
                d["current_version"],
                d["last_status"],
                d["last_seen"] or "-",
            ]
            for d in devices
        ],
    )


def cmd_reports(args: argparse.Namespace) -> None:
    params = {"limit": args.limit, **({"device_id": args.device} if args.device else {})}
    reports = _api(args).call("GET", "/reports", params=params)
    _print_table(
        ["TIME", "DEVICE", "FROM", "TO", "NOW ON", "STATUS", "STAGE", "ERROR"],
        [
            [
                r["created_at"],
                r["device_id"],
                r["from_version"],
                r["to_version"],
                r["installed_version"],
                r["status"],
                r["stage"],
                r["error"],
            ]
            for r in reports
        ],
    )


def cmd_provision(args: argparse.Namespace) -> None:
    """Load a device's identity (id, tenant, model, token) and the trusted public key onto it."""
    if not matches(DEVICE_ID_RE, args.device_id):
        raise AdminError(f"invalid device id {args.device_id!r}")
    source = args.data_dir / "credentials" / f"{args.device_id}.json"
    if not source.is_file():
        raise AdminError(
            f"no credentials for {args.device_id} in {source.parent}; the server writes them for "
            "its seeded devices on first start"
        )
    if not args.public_key.is_file():
        raise AdminError(f"public key {args.public_key} not found; run 'python -m ota.admin keygen'")
    args.device_dir.mkdir(parents=True, exist_ok=True)
    write_secret(args.device_dir / "identity.json", source.read_bytes())
    shutil.copyfile(args.public_key, args.device_dir / "signing.pub")
    print(f"provisioned {args.device_id} in {args.device_dir}: identity.json + signing.pub")


# entry point ----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ota.admin", description="OTA admin tool")
    parser.add_argument(
        "--server",
        default=os.environ.get("OTA_SERVER", "http://127.0.0.1:8000"),
        help="server URL (default: http://127.0.0.1:8000 or $OTA_SERVER)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("OTA_DATA_DIR", "var")),
        help="the server's data folder (default: ./var or $OTA_DATA_DIR)",
    )
    parser.add_argument(
        "--admin-token",
        default=os.environ.get("OTA_ADMIN_TOKEN"),
        help="admin token (default: $OTA_ADMIN_TOKEN, else <data-dir>/credentials/admin.token)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def target(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tenant", required=True, help="e.g. acme")
        p.add_argument("--model", required=True, help="hardware model, e.g. thermo-v1")

    p = sub.add_parser("keygen", help="create the release signing key pair")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_KEY_DIR)
    p.add_argument("--force", action="store_true", help="overwrite an existing key")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("publish", help="store, sign and register a new release")
    p.add_argument("version", help="e.g. 1.1.0")
    p.add_argument("file", help="the update file")
    target(p)
    p.add_argument("--rollout", type=int, default=100, help="percent of devices (default 100)")
    p.add_argument("--notes", default="")
    p.add_argument("--key", type=Path, default=DEFAULT_KEY_DIR / PRIVATE_KEY_NAME)
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("releases", help="list releases")
    p.add_argument("--tenant")
    p.add_argument("--model")
    p.set_defaults(func=cmd_releases)

    p = sub.add_parser("rollout", help="change what percent of devices get a release")
    p.add_argument("version")
    p.add_argument("percent", type=int)
    target(p)
    p.set_defaults(func=cmd_rollout)

    p = sub.add_parser("revoke", help="stop offering a release")
    p.add_argument("version")
    target(p)
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("devices", help="list devices and the version each one reported")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("reports", help="list update results reported by devices")
    p.add_argument("--device")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_reports)

    p = sub.add_parser("provision", help="copy a seeded device's identity and the public key into a device folder")
    p.add_argument("device_id")
    p.add_argument("device_dir", type=Path)
    p.add_argument("--public-key", type=Path, default=DEFAULT_KEY_DIR / PUBLIC_KEY_NAME)
    p.set_defaults(func=cmd_provision)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except AdminError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
