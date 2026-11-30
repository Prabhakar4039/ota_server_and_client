"""First-start seeding: the admin token and three devices, each with its own credential.

The plaintext tokens exist only in the files written here (data-dir/credentials/). The
database keeps their hashes. In a real fleet these files would be loaded onto each device at
the factory; here `python -m ota.admin provision` copies one into a device folder.
"""

from __future__ import annotations

import json
from pathlib import Path

from ota.fileutil import write_secret
from ota.server.auth import hash_token, new_token
from ota.server.store import Store

# Two tenants and two hardware models, so wrong-tenant and wrong-model cases can be shown.
SEED_DEVICES = (
    ("device-001", "acme", "thermo-v1"),
    ("device-002", "acme", "thermo-v2"),
    ("device-003", "globex", "thermo-v1"),
)
ADMIN_TOKEN_FILE = "admin.token"


def ensure_seeded(store: Store, credentials_dir: Path) -> bool:
    """Seed a fresh database. Returns False (and does nothing) if it is already seeded."""
    if store.is_seeded():
        return False
    credentials_dir = Path(credentials_dir)
    credentials_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for device_id, tenant, model in SEED_DEVICES:
        token = new_token()
        identity = {"device_id": device_id, "hardware_model": model, "tenant": tenant, "token": token}
        write_secret(credentials_dir / f"{device_id}.json", (json.dumps(identity, indent=2) + "\n").encode())
        rows.append((device_id, tenant, model, hash_token(token)))

    admin_token = new_token()
    write_secret(credentials_dir / ADMIN_TOKEN_FILE, (admin_token + "\n").encode())

    # Files first, database last: if we crash in between, the next start simply seeds again
    # with new tokens and overwrites the files.
    store.seed(hash_token(admin_token), rows)
    return True
