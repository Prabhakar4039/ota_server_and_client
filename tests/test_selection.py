from ota.server.selection import choose_release, in_rollout, rollout_bucket
from ota.server.store import Release


def release(version, *, channel="stable", rollout=100, revoked=False):
    return Release(
        version=version,
        channel=channel,
        sha256="0" * 64,
        size=1,
        manifest={},
        signature="",
        rollout=rollout,
        revoked=revoked,
        notes="",
        created_at="",
    )


def pick(releases, current="1.0.0", device="device-001", channel="stable"):
    chosen = choose_release(releases, device, channel, current)
    return chosen.version if chosen else None


def test_newest_newer_release_wins_regardless_of_order():
    assert pick([release("1.2.0"), release("1.10.0"), release("1.1.0")]) == "1.10.0"


def test_nothing_newer_means_no_update():
    assert pick([release("0.9.0"), release("1.0.0")]) is None
    assert pick([]) is None


def test_other_channels_are_ignored():
    assert pick([release("2.0.0", channel="beta"), release("1.1.0")]) == "1.1.0"
    assert pick([release("2.0.0", channel="beta")], channel="beta") == "2.0.0"


def test_revoked_releases_are_skipped():
    assert pick([release("1.1.0"), release("1.2.0", revoked=True)]) == "1.1.0"


def test_rollout_zero_reaches_nobody_and_hundred_reaches_everybody():
    devices = [f"device-{n}" for n in range(200)]
    assert not any(in_rollout(d, release("1.1.0", rollout=0)) for d in devices)
    assert all(in_rollout(d, release("1.1.0", rollout=100)) for d in devices)


def test_device_outside_a_partial_rollout_falls_back_to_older_release():
    releases = [release("1.1.0"), release("1.2.0", rollout=0)]
    assert pick(releases) == "1.1.0"


def test_bucket_is_stable_and_in_range():
    assert rollout_bucket("device-7", "1.1.0") == rollout_bucket("device-7", "1.1.0")
    assert all(0 <= rollout_bucket(f"d{n}", "1.1.0") < 100 for n in range(500))


def test_raising_a_rollout_only_adds_devices():
    devices = [f"device-{n}" for n in range(500)]
    at_10 = {d for d in devices if in_rollout(d, release("1.1.0", rollout=10))}
    at_50 = {d for d in devices if in_rollout(d, release("1.1.0", rollout=50))}
    assert at_10 <= at_50


def test_rollout_percentage_is_roughly_honoured():
    devices = [f"device-{n}" for n in range(2000)]
    share = sum(in_rollout(d, release("1.1.0", rollout=25)) for d in devices) / len(devices)
    assert 0.20 < share < 0.30
