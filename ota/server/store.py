"""SQLite persistence for releases, known devices and update reports."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    version     TEXT PRIMARY KEY,
    channel     TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    size        INTEGER NOT NULL CHECK (size > 0),
    manifest    TEXT NOT NULL,
    signature   TEXT NOT NULL,
    rollout     INTEGER NOT NULL DEFAULT 100 CHECK (rollout BETWEEN 0 AND 100),
    revoked     INTEGER NOT NULL DEFAULT 0,
    notes       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_releases_channel ON releases (channel);
CREATE INDEX IF NOT EXISTS idx_releases_sha256 ON releases (sha256);

CREATE TABLE IF NOT EXISTS devices (
    device_id        TEXT PRIMARY KEY,
    channel          TEXT NOT NULL,
    current_version  TEXT NOT NULL,
    last_seen        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id     TEXT NOT NULL,
    from_version  TEXT NOT NULL,
    to_version    TEXT NOT NULL,
    status        TEXT NOT NULL,
    stage         TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_device ON reports (device_id);
"""

REPORT_STATUSES = ("success", "failed", "rolled_back")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DuplicateReleaseError(Exception):
    """A release with this version already exists. Published versions are immutable."""


@dataclass(frozen=True)
class Release:
    version: str
    channel: str
    sha256: str
    size: int
    manifest: dict
    signature: str
    rollout: int
    revoked: bool
    notes: str
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Release:
        return cls(
            version=row["version"],
            channel=row["channel"],
            sha256=row["sha256"],
            size=row["size"],
            manifest=json.loads(row["manifest"]),
            signature=row["signature"],
            rollout=row["rollout"],
            revoked=bool(row["revoked"]),
            notes=row["notes"],
            created_at=row["created_at"],
        )


class Store:
    """All database access goes through this class. Each call uses its own short connection,
    which keeps it safe to use from Flask's request threads."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.executescript(SCHEMA)
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.db_path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()  # closing without commit rolls back, so a failed call leaves no partial write

    # releases -----------------------------------------------------------------

    def add_release(
        self,
        *,
        version: str,
        channel: str,
        sha256: str,
        size: int,
        manifest: dict,
        signature: str,
        rollout: int = 100,
        notes: str = "",
    ) -> None:
        try:
            with self._connect() as con:
                con.execute(
                    """INSERT INTO releases
                       (version, channel, sha256, size, manifest, signature, rollout, notes, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        version,
                        channel,
                        sha256,
                        size,
                        json.dumps(manifest, sort_keys=True),
                        signature,
                        rollout,
                        notes,
                        utc_now(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateReleaseError(f"version {version} is already published") from exc

    def get_release(self, version: str) -> Release | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM releases WHERE version = ?", (version,)).fetchone()
        return Release.from_row(row) if row else None

    def list_releases(self, channel: str | None = None) -> list[Release]:
        with self._connect() as con:
            if channel is None:
                rows = con.execute("SELECT * FROM releases ORDER BY created_at").fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM releases WHERE channel = ? ORDER BY created_at", (channel,)
                ).fetchall()
        return [Release.from_row(row) for row in rows]

    def set_rollout(self, version: str, percent: int) -> bool:
        with self._connect() as con:
            cur = con.execute("UPDATE releases SET rollout = ? WHERE version = ?", (percent, version))
        return cur.rowcount == 1

    def revoke(self, version: str) -> bool:
        with self._connect() as con:
            cur = con.execute("UPDATE releases SET revoked = 1 WHERE version = ?", (version,))
        return cur.rowcount == 1

    def is_artifact_available(self, sha256: str) -> bool:
        """An artifact can be downloaded only while some non-revoked release points at it."""
        with self._connect() as con:
            row = con.execute(
                "SELECT 1 FROM releases WHERE sha256 = ? AND revoked = 0 LIMIT 1", (sha256,)
            ).fetchone()
        return row is not None

    # devices ------------------------------------------------------------------

    def touch_device(self, device_id: str, channel: str, current_version: str) -> None:
        with self._connect() as con:
            con.execute(
                """INSERT INTO devices (device_id, channel, current_version, last_seen)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (device_id) DO UPDATE SET
                       channel = excluded.channel,
                       current_version = excluded.current_version,
                       last_seen = excluded.last_seen""",
                (device_id, channel, current_version, utc_now()),
            )

    def list_devices(self) -> list[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM devices ORDER BY last_seen DESC").fetchall()
        return [dict(row) for row in rows]

    # reports ------------------------------------------------------------------

    def add_report(
        self,
        *,
        device_id: str,
        from_version: str,
        to_version: str,
        status: str,
        stage: str = "",
        error: str = "",
    ) -> None:
        with self._connect() as con:
            con.execute(
                """INSERT INTO reports
                   (device_id, from_version, to_version, status, stage, error, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (device_id, from_version, to_version, status, stage, error, utc_now()),
            )

    def list_reports(self, device_id: str | None = None, limit: int = 50) -> list[dict]:
        with self._connect() as con:
            if device_id is None:
                rows = con.execute("SELECT * FROM reports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM reports WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                    (device_id, limit),
                ).fetchall()
        return [dict(row) for row in rows]
