"""Device command line.

    python -m ota.client update      check for an update and install it (default)
    python -m ota.client status      show what the device is running

Exit codes:
    0   updated, or already up to date
    1   update failed or was rolled back; the device still runs a complete, verified version
    2   update server unreachable; nothing changed
    3   local problem (missing public key, unreadable state file)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from ota.client.api import UpdateServer
from ota.client.errors import ServerUnavailableError, StateError, UpdateError
from ota.client.state import StateFile
from ota.client.updater import Updater
from ota.fileutil import sha256_file
from ota.signing import load_public_key
from ota.validation import CHANNEL_RE, DEFAULT_CHANNEL, DEVICE_ID_RE, matches

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNREACHABLE = 2
EXIT_LOCAL_ERROR = 3

log = logging.getLogger("ota.client")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ota.client",
        description="OTA device client",
        epilog="exit codes: 0 ok, 1 failed/rolled back, 2 server unreachable, 3 local error",
    )
    parser.add_argument("command", nargs="?", default="update", choices=["update", "status"])
    parser.add_argument(
        "--server",
        default=os.environ.get("OTA_SERVER", "http://127.0.0.1:8000"),
        help="update server URL (default: http://127.0.0.1:8000 or $OTA_SERVER)",
    )
    parser.add_argument(
        "--device-id",
        default=os.environ.get("OTA_DEVICE_ID", "device-001"),
        help="this device's id (default: device-001 or $OTA_DEVICE_ID)",
    )
    parser.add_argument("--device-dir", type=Path, default=Path("device"), help="default: ./device")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL, help="release channel (default: stable)")
    parser.add_argument(
        "--public-key", type=Path, default=Path("keys/signing.pub"), help="default: keys/signing.pub"
    )
    parser.add_argument("--retries", type=int, default=3, help="attempts per network step (default 3)")
    parser.add_argument("--backoff", type=float, default=0.5, help="first retry delay in seconds")
    parser.add_argument("--timeout", type=float, default=10.0, help="network timeout in seconds")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    return parser


def _setup_logging(log_file: Path, verbose: bool) -> list[logging.Handler]:
    logger = logging.getLogger("ota")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    to_file = logging.FileHandler(log_file, encoding="utf-8")
    to_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))

    handlers: list[logging.Handler] = [console, to_file]
    for handler in handlers:
        logger.addHandler(handler)
    return handlers


def _teardown_logging(handlers: list[logging.Handler]) -> None:
    logger = logging.getLogger("ota")
    for handler in handlers:
        logger.removeHandler(handler)
        handler.close()


def show_status(device_dir: Path) -> int:
    try:
        state = StateFile(device_dir / "state.json").load()
    except StateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_LOCAL_ERROR
    active = device_dir / "app.data"
    status = {
        "version": state.version,
        "previous_version": state.previous_version,
        "active_file_sha256": sha256_file(active) if active.exists() else None,
        "pending": state.pending,
        "last_result": state.last_result,
    }
    print(json.dumps(status, indent=2))
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not matches(DEVICE_ID_RE, args.device_id):
        parser.error("--device-id must be 1-64 of: letters digits . _ -")
    if not matches(CHANNEL_RE, args.channel):
        parser.error("--channel must be lowercase letters, digits or -")

    if args.command == "status":
        return show_status(args.device_dir)

    args.device_dir.mkdir(parents=True, exist_ok=True)
    handlers = _setup_logging(args.device_dir / "ota.log", args.verbose)
    try:
        return _run_update(args)
    finally:
        _teardown_logging(handlers)


def _run_update(args: argparse.Namespace) -> int:
    try:
        public_key = load_public_key(args.public_key)
    except (OSError, ValueError) as exc:
        log.error("cannot load public key %s: %s", args.public_key, exc)
        return EXIT_LOCAL_ERROR

    server = UpdateServer(args.server, timeout=args.timeout, retries=args.retries, backoff=args.backoff)
    updater = Updater(args.device_dir, server, public_key, device_id=args.device_id, channel=args.channel)
    try:
        result = updater.run()
    except ServerUnavailableError as exc:
        log.error("%s; device unchanged", exc)
        return EXIT_UNREACHABLE
    except StateError as exc:
        log.error("%s", exc)
        return EXIT_LOCAL_ERROR
    except UpdateError as exc:
        log.error("update failed: %s; device unchanged", exc)
        return EXIT_FAILED

    return EXIT_OK if result.ok else EXIT_FAILED
