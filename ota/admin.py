"""Admin command line for the update server. Run it on the server machine.

python -m ota.admin keygen
python -m ota.admin publish 1.1.0 samples/app-1.1.0.txt --notes "dark mode"
python -m ota.admin releases
python -m ota.admin rollout 1.1.0 25
python -m ota.admin revoke 1.1.0
python -m ota.admin devices
python -m ota.admin reports --device device-001
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from ota.fileutil import sha256_file
from ota.server.store import DuplicateReleaseError, Store
from ota.signing import generate_keypair, load_private_key, sign_manifest
from ota.validation import CHANNEL_RE, DEFAULT_CHANNEL, matches
from ota.versions import is_valid_version

DEFAULT_KEY_DIR = Path("keys")
PRIVATE_KEY_NAME = "signing.key"
PUBLIC_KEY_NAME = "signing.pub"


class AdminError(Exception):
    pass


def _store(args: argparse.Namespace) -> Store:
    return Store(args.data_dir / "ota.db")


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    if not rows:
        print("(none)")
        return
    text_rows = [[str(cell) for cell in row] for row in rows]
    widths = [max(len(cell) for cell in column) for column in zip(headers, *text_rows, strict=True)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True)))
    print("  ".join("-" * w for w in widths))
    for row in text_rows:
        print("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)))


def _check_rollout(percent: int) -> None:
    if not 0 <= percent <= 100:
        raise AdminError("rollout must be between 0 and 100")


# commands ---------------------------------------------------------------------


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
    if not matches(CHANNEL_RE, args.channel):
        raise AdminError(f"invalid channel {args.channel!r}")
    _check_rollout(args.rollout)

    source = Path(args.file)
    if not source.is_file():
        raise AdminError(f"file not found: {source}")
    if source.stat().st_size == 0:
        raise AdminError(f"{source} is empty")

    store = _store(args)
    if store.get_release(args.version) is not None:
        raise AdminError(
            f"version {args.version} is already published; versions are immutable, "
            "publish a new version instead"
        )
    try:
        private_key = load_private_key(args.key)
    except FileNotFoundError:
        raise AdminError(f"signing key {args.key} not found; run 'python -m ota.admin keygen'") from None

    # Copy first, then hash the copy, so the stored bytes are exactly the bytes that get signed.
    blob_dir = args.data_dir / "blobs"
    blob_dir.mkdir(parents=True, exist_ok=True)
    tmp = blob_dir / f".incoming-{os.getpid()}"
    shutil.copyfile(source, tmp)
    sha256 = sha256_file(tmp)
    size = tmp.stat().st_size
    os.replace(tmp, blob_dir / sha256)  # content-addressed: the file name is its own hash

    manifest = {"channel": args.channel, "sha256": sha256, "size": size, "version": args.version}
    signature = sign_manifest(manifest, private_key)
    try:
        store.add_release(
            version=args.version,
            channel=args.channel,
            sha256=sha256,
            size=size,
            manifest=manifest,
            signature=signature,
            rollout=args.rollout,
            notes=args.notes,
        )
    except DuplicateReleaseError as exc:
        raise AdminError(str(exc)) from exc

    print(
        f"published {args.version} on '{args.channel}' to {args.rollout}% of devices: "
        f"{size} bytes, sha256 {sha256[:16]}..."
    )


def cmd_releases(args: argparse.Namespace) -> None:
    releases = _store(args).list_releases(args.channel)
    _print_table(
        ["VERSION", "CHANNEL", "ROLLOUT", "STATUS", "SIZE", "SHA256", "CREATED", "NOTES"],
        [
            [
                r.version,
                r.channel,
                f"{r.rollout}%",
                "revoked" if r.revoked else "active",
                r.size,
                r.sha256[:12],
                r.created_at,
                r.notes,
            ]
            for r in releases
        ],
    )


def cmd_rollout(args: argparse.Namespace) -> None:
    _check_rollout(args.percent)
    if not _store(args).set_rollout(args.version, args.percent):
        raise AdminError(f"no release with version {args.version}")
    print(f"{args.version} now offered to {args.percent}% of devices")


def cmd_revoke(args: argparse.Namespace) -> None:
    if not _store(args).revoke(args.version):
        raise AdminError(f"no release with version {args.version}")
    print(f"{args.version} revoked: it will no longer be offered or downloadable")


def cmd_devices(args: argparse.Namespace) -> None:
    devices = _store(args).list_devices()
    _print_table(
        ["DEVICE", "CHANNEL", "VERSION", "LAST SEEN"],
        [[d["device_id"], d["channel"], d["current_version"], d["last_seen"]] for d in devices],
    )


def cmd_reports(args: argparse.Namespace) -> None:
    reports = _store(args).list_reports(args.device, args.limit)
    _print_table(
        ["TIME", "DEVICE", "FROM", "TO", "STATUS", "STAGE", "ERROR"],
        [
            [
                r["created_at"],
                r["device_id"],
                r["from_version"],
                r["to_version"],
                r["status"],
                r["stage"],
                r["error"],
            ]
            for r in reports
        ],
    )


# entry point ------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ota.admin", description=__doc__.split("\n")[0])
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("OTA_DATA_DIR", "var")),
        help="server data folder (default: ./var or $OTA_DATA_DIR)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("keygen", help="create the release signing key pair")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_KEY_DIR)
    p.add_argument("--force", action="store_true", help="overwrite an existing key")
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("publish", help="sign and publish a new release")
    p.add_argument("version", help="e.g. 1.1.0")
    p.add_argument("file", help="the update file to publish")
    p.add_argument("--channel", default=DEFAULT_CHANNEL)
    p.add_argument("--rollout", type=int, default=100, help="percent of devices (default 100)")
    p.add_argument("--notes", default="")
    p.add_argument("--key", type=Path, default=DEFAULT_KEY_DIR / PRIVATE_KEY_NAME)
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("releases", help="list releases")
    p.add_argument("--channel")
    p.set_defaults(func=cmd_releases)

    p = sub.add_parser("rollout", help="change what percent of devices get a release")
    p.add_argument("version")
    p.add_argument("percent", type=int)
    p.set_defaults(func=cmd_rollout)

    p = sub.add_parser("revoke", help="stop offering a release")
    p.add_argument("version")
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("devices", help="list devices that have checked in")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("reports", help="list update results reported by devices")
    p.add_argument("--device")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_reports)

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
