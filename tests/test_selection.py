"""Which release a device is offered: tenant, hardware model, revocation, version and rollout."""

import itertools
import string

import pytest

from ota.server.selection import choose_release, in_rollout, rollout_bucket
from ota.server.store import Device, Release

# 2,000 device ids: 1,000 numeric-style ("device-0000" ... "device-0999") and 1,000 purely
# alphabetic ("aaa", "aab", ... "jjj"), so the rollout is checked on both kinds of id.
NUMERIC_IDS = [f"device-{n:04d}" for n in range(1000)]
ALPHABETIC_IDS = ["".join(letters) for letters in itertools.product(string.ascii_lowercase[:10], repeat=3)]
ALL_IDS = NUMERIC_IDS + ALPHABETIC_IDS


def device(device_id="device-001", tenant="acme", model="thermo-v1"):
    return Device(device_id, tenant, model, "0.0.0", "", None)


def release(version, *, tenant="acme", model="thermo-v1", rollout=100, revoked=False):
    return Release(
        id=0,
        tenant=tenant,
        hardware_model=model,
        version=version,
        sha256="0" * 64,
        size=1,
        manifest={},
        signature="",
        rollout=rollout,
        revoked=revoked,
        notes="",
        created_at="",
    )


def pick(releases, current="1.0.0", target=None):
    chosen = choose_release(releases, target or device(), current)
    return chosen.version if chosen else None


def test_id_population_has_1000_plus_ids_including_alphabetic_ones():
    assert len(set(ALL_IDS)) == 2000
    assert len(ALPHABETIC_IDS) == 1000 and all(i.isalpha() for i in ALPHABETIC_IDS)


def test_newest_newer_release_wins_regardless_of_order():
    assert pick([release("1.2.0"), release("1.10.0"), release("1.1.0")]) == "1.10.0"


def test_nothing_newer_means_no_update():
    assert pick([release("0.9.0"), release("1.0.0")]) is None
    assert pick([]) is None


@pytest.mark.parametrize(
    ("tenant", "model", "expected"),
    [
        ("acme", "thermo-v1", "1.1.0"),  # exact match
        ("acme", "thermo-v2", None),  # same tenant, wrong model
        ("globex", "thermo-v1", None),  # same model, wrong tenant
        ("globex", "thermo-v2", None),  # both wrong
    ],
)
def test_tenant_and_model_must_both_match(tenant, model, expected):
    assert pick([release("1.1.0")], target=device(tenant=tenant, model=model)) == expected


def test_each_target_gets_its_own_newest_release():
    releases = [release("1.1.0"), release("2.0.0", model="thermo-v2"), release("3.0.0", tenant="globex")]
    assert pick(releases) == "1.1.0"
    assert pick(releases, target=device(model="thermo-v2")) == "2.0.0"
    assert pick(releases, target=device(tenant="globex")) == "3.0.0"


def test_revoked_releases_are_skipped():
    assert pick([release("1.1.0"), release("1.2.0", revoked=True)]) == "1.1.0"


def test_device_outside_a_partial_rollout_falls_back_to_older_release():
    assert pick([release("1.1.0"), release("1.2.0", rollout=0)]) == "1.1.0"


@pytest.mark.parametrize("ids", [NUMERIC_IDS, ALPHABETIC_IDS], ids=["numeric-ids", "alphabetic-ids"])
@pytest.mark.parametrize(("percent", "low", "high"), [(0, 0.0, 0.0), (25, 0.20, 0.30), (100, 1.0, 1.0)])
def test_rollout_share_at_0_25_and_100_percent(ids, percent, low, high):
    share = sum(in_rollout(i, release("1.1.0", rollout=percent)) for i in ids) / len(ids)
    assert low <= share <= high


def test_bucket_is_deterministic_and_in_range():
    assert [rollout_bucket(i, "1.1.0") for i in ALL_IDS] == [rollout_bucket(i, "1.1.0") for i in ALL_IDS]
    assert all(0 <= rollout_bucket(i, "1.1.0") < 100 for i in ALL_IDS)


def test_raising_a_rollout_only_adds_devices():
    previous: set[str] = set()
    for percent in (0, 10, 25, 50, 75, 100):
        current = {i for i in ALL_IDS if in_rollout(i, release("1.1.0", rollout=percent))}
        assert previous <= current
        previous = current
    assert previous == set(ALL_IDS)
