"""SQLite persistence: settings, devices, releases and status reports."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    device_id        TEXT PRIMARY KEY,
    tenant           TEXT NOT NULL,
    hardware_model   TEXT NOT NULL,
    token_hash       TEXT NOT NULL UNIQUE,
    current_version  TEXT NOT NULL DEFAULT '0.0.0',
    last_status      TEXT NOT NULL DEFAULT '',
    last_seen        TEXT
);

CREATE TABLE IF NOT EXISTS releases (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant          TEXT NOT NULL,
    hardware_model  TEXT NOT NULL,
    version         TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    size            INTEGER NOT NULL CHECK (size > 0),
    manifest        TEXT NOT NULL,
    signature       TEXT NOT NULL,
    rollout         INTEGER NOT NULL DEFAULT 100 CHECK (rollout BETWEEN 0 AND 100),
    revoked         INTEGER NOT NULL DEFAULT 0,
    notes           TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    UNIQUE (tenant, hardware_model, version)
);
CREATE INDEX IF NOT EXISTS idx_releases_sha256 ON releases (sha256);

CREATE TABLE IF NOT EXISTS reports (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id          TEXT NOT NULL UNIQUE,
    device_id          TEXT NOT NULL REFERENCES devices (device_id),
    from_version       TEXT NOT NULL,
    to_version         TEXT NOT NULL,
    installed_version  TEXT NOT NULL,
    status             TEXT NOT NULL,
    stage              TEXT NOT NULL DEFAULT '',
    error              TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_device ON reports (device_id);
"""

REPORT_STATUSES = ("success", "failed", "rolled_back")
ADMIN_TOKEN_SETTING = "admin_token_hash"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DuplicateReleaseError(Exception):
    """This tenant/model already has a release with this version. Versions are immutable."""


@dataclass(frozen=True)
class Device:
    device_id: str
    tenant: str
    hardware_model: str
    current_version: str
    last_status: str
    last_seen: str | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Device:
        return cls(
            device_id=row["device_id"],
            tenant=row["tenant"],
            hardware_model=row["hardware_model"],
            current_version=row["current_version"],
            last_status=row["last_status"],
            last_seen=row["last_seen"],
        )

    def to_json(self) -> dict:
        return asdict(self)  # never includes the token hash: it is not a field


@dataclass(frozen=True)
class Release:
    id: int
    tenant: str
    hardware_model: str
    version: str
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
            id=row["id"],
            tenant=row["tenant"],
            hardware_model=row["hardware_model"],
            version=row["version"],
            sha256=row["sha256"],
            size=row["size"],
            manifest=json.loads(row["manifest"]),
            signature=row["signature"],
            rollout=row["rollout"],
            revoked=bool(row["revoked"]),
            notes=row["notes"],
            created_at=row["created_at"],
        )

    def to_json(self) -> dict:
        return asdict(self)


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
        con.execute("PRAGMA foreign_keys = ON")
        try:
            yield con
            con.commit()
        finally:
            con.close()  # closing without commit rolls back, so a failed call leaves no partial write

    # settings and seeding -------------------------------------------------------------

    def get_setting(self, key: str) -> str | None:
        with self._connect() as con:
            row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def is_seeded(self) -> bool:
        return self.get_setting(ADMIN_TOKEN_SETTING) is not None

    def seed(self, admin_token_hash: str, devices: Iterable[tuple[str, str, str, str]]) -> None:
        """Create the admin token and the seeded devices in ONE transaction, so a crash can
        never leave a half-seeded database. devices: (device_id, tenant, model, token_hash)."""
        with self._connect() as con:
            con.executemany(
                "INSERT INTO devices (device_id, tenant, hardware_model, token_hash) VALUES (?, ?, ?, ?)",
                devices,
            )
            con.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (ADMIN_TOKEN_SETTING, admin_token_hash))

    # devices ----------------------------------------------------------------------------

    def device_for_token(self, token_hash: str) -> Device | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM devices WHERE token_hash = ?", (token_hash,)).fetchone()
        return Device.from_row(row) if row else None

    def get_device(self, device_id: str) -> Device | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        return Device.from_row(row) if row else None

    def list_devices(self) -> list[Device]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM devices ORDER BY device_id").fetchall()
        return [Device.from_row(row) for row in rows]

    def touch_device(self, device_id: str, current_version: str) -> None:
        """Record an update check: the authenticated device's version and when it was seen."""
        with self._connect() as con:
            con.execute(
                "UPDATE devices SET current_version = ?, last_seen = ? WHERE device_id = ?",
                (current_version, utc_now(), device_id),
            )

    # releases ---------------------------------------------------------------------------

    def add_release(
        self,
        *,
        tenant: str,
        hardware_model: str,
        version: str,
        sha256: str,
        size: int,
        manifest: dict,
        signature: str,
        rollout: int = 100,
        notes: str = "",
    ) -> Release:
        try:
            with self._connect() as con:
                cur = con.execute(
                    """INSERT INTO releases (tenant, hardware_model, version, sha256, size, manifest,
                                             signature, rollout, notes, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        tenant,
                        hardware_model,
                        version,
                        sha256,
                        size,
                        json.dumps(manifest, sort_keys=True),
                        signature,
                        rollout,
                        notes,
                        utc_now(),
                    ),
                )
                release_id = cur.lastrowid
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" not in str(exc):
                raise
            raise DuplicateReleaseError(
                f"version {version} is already published for {tenant}/{hardware_model}"
            ) from exc
        release = self.get_release(release_id)
        assert release is not None
        return release

    def get_release(self, release_id: int) -> Release | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM releases WHERE id = ?", (release_id,)).fetchone()
        return Release.from_row(row) if row else None

    def find_release(self, tenant: str, hardware_model: str, version: str) -> Release | None:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM releases WHERE tenant = ? AND hardware_model = ? AND version = ?",
                (tenant, hardware_model, version),
            ).fetchone()
        return Release.from_row(row) if row else None

    def list_releases(self, tenant: str | None = None, hardware_model: str | None = None) -> list[Release]:
        query, params = "SELECT * FROM releases WHERE 1 = 1", []
        if tenant is not None:
            query += " AND tenant = ?"
            params.append(tenant)
        if hardware_model is not None:
            query += " AND hardware_model = ?"
            params.append(hardware_model)
        with self._connect() as con:
            rows = con.execute(query + " ORDER BY id", params).fetchall()
        return [Release.from_row(row) for row in rows]

    def update_release(
        self, release_id: int, *, rollout: int | None = None, revoked: bool | None = None
    ) -> Release | None:
        with self._connect() as con:
            if rollout is not None:
                con.execute("UPDATE releases SET rollout = ? WHERE id = ?", (rollout, release_id))
            if revoked is not None:
                con.execute("UPDATE releases SET revoked = ? WHERE id = ?", (int(revoked), release_id))
        return self.get_release(release_id)

    def is_artifact_available(self, sha256: str, tenant: str, hardware_model: str) -> bool:
        """A device may download an artifact only while a non-revoked release for its own
        tenant and hardware model points at it."""
        with self._connect() as con:
            row = con.execute(
                """SELECT 1 FROM releases
                   WHERE sha256 = ? AND tenant = ? AND hardware_model = ? AND revoked = 0 LIMIT 1""",
                (sha256, tenant, hardware_model),
            ).fetchone()
        return row is not None

    # status reports ---------------------------------------------------------------------

    def save_status_report(
        self,
        *,
        report_id: str,
        device_id: str,
        from_version: str,
        to_version: str,
        installed_version: str,
        status: str,
        stage: str = "",
        error: str = "",
    ) -> bool:
        """Store a report and update the device record in one transaction.

        Returns False (and changes nothing) when this report_id was already received, so a
        client that retries a report it is unsure about can never apply it twice.
        """
        now = utc_now()
        try:
            with self._connect() as con:
                con.execute(
                    """INSERT INTO reports (report_id, device_id, from_version, to_version,
                                            installed_version, status, stage, error, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (report_id, device_id, from_version, to_version, installed_version, status, stage, error, now),
                )
                con.execute(
                    """UPDATE devices SET current_version = ?, last_status = ?, last_seen = ?
                       WHERE device_id = ?""",
                    (installed_version, status, now, device_id),
                )
        except sqlite3.IntegrityError as exc:
            if "UNIQUE" not in str(exc):
                raise
            return False
        return True

    def list_reports(self, device_id: str | None = None, limit: int = 50) -> list[dict]:
        with self._connect() as con:
            if device_id is None:
                rows = con.execute("SELECT * FROM reports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM reports WHERE device_id = ? ORDER BY id DESC LIMIT ?", (device_id, limit)
                ).fetchall()
        return [dict(row) for row in rows]
