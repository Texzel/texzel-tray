"""The rest of the tool: target rules, renew, rotate, bundle and the clock."""

from __future__ import annotations

import json
import tarfile

import pytest
from conftest import COMMIT, days, make_repo, now
from tuf.api.exceptions import ExpiredMetadataError

from texzel_updates.custom import InvalidTarget, TargetSpec, parse_requires
from texzel_updates.repo import ReleaseError
from texzel_updates.verify import verify_repo


def spec(**over) -> TargetSpec:
    values = dict(part="fw", board="cv1", version="4.1.0", channel="stable", commit=COMMIT)
    values.update(over)
    return TargetSpec(**values)


# ---- the custom fields and channels -------------------------------------------------------------


@pytest.mark.parametrize(
    "over,message",
    [
        ({"part": "radio"}, "part must be one of"),
        ({"channel": "nightly"}, "channel must be one of"),
        ({"version": "4.1"}, "is not X.Y.Z"),
        ({"version": "4.1.0-beta.1"}, "does not fit channel stable"),
        ({"channel": "beta"}, "does not fit channel beta"),
        ({"board": None}, "needs a board"),
        ({"part": "app", "board": "cv1"}, "only a fw target has a board"),
        ({"part": "lib", "board": None}, "needs a name"),
        ({"name": "proto"}, "only a lib target has a name"),
        ({"commit": "v4.1.0"}, "commit must be"),
        ({"released": "yesterday"}, "released must be a date"),
        ({"security": True}, "needs a floor"),
        ({"floor": "4.1"}, "floor"),
        ({"requires": {"proto": "1"}}, "requires.proto"),
        ({"requires": {"server_api": 1.2}}, "requires.server_api"),
    ],
)
def test_bad_fields_are_refused(over, message):
    with pytest.raises(InvalidTarget, match=message):
        spec(**over).validate()


def test_a_beta_and_a_dev_version_fit_their_channels():
    spec(version="4.2.0-beta.1", channel="beta").validate()
    spec(version="4.2.0-dev.3", channel="dev").validate()


def test_the_path_must_sit_in_the_folder_of_its_part(tmp_path):
    from texzel_updates.repo import Repository

    file = tmp_path / "texzel-fw-4.1.0.bin"
    file.write_bytes(b"x")
    assert Repository.target_path(spec(), file) == "fw/cv1/stable/texzel-fw-4.1.0.bin"
    assert Repository.target_path(spec(part="app", board=None), tmp_path / "texzel-4.1.0.apk") == "app/stable/texzel-4.1.0.apk"
    assert Repository.target_path(spec(part="lib", board=None, name="proto"), tmp_path / "texzel-proto-4.1.0.tar.gz") == "lib/proto/texzel-proto-4.1.0.tar.gz"
    with pytest.raises(InvalidTarget, match="must contain the version"):
        Repository.target_path(spec(), tmp_path / "texzel-fw-9.9.9.bin")


def test_requires_pairs():
    assert parse_requires(["proto=1", "server_api=>=1.2"]) == {"proto": 1, "server_api": ">=1.2"}
    with pytest.raises(InvalidTarget):
        parse_requires(["proto"])


def test_a_release_never_changes(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0")
    version = repo.versions("targets")[-1]
    # The same release again is a no-op.
    site.release(tmp_path, "4.1.0")
    assert repo.versions("targets")[-1] == version
    # The same version with other content is refused: it would be a different release under the same name.
    with pytest.raises(ReleaseError, match="Releases never change"):
        site.release(tmp_path, "4.1.0", content=b"another build")
    assert repo.versions("targets")[-1] == version


def test_a_security_release_carries_its_floor(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0", security=True, floor="4.1.0")
    repo.refresh([keys.online], now())
    client = site.client(tmp_path / "cache")
    client.refresh()
    custom = client.get_targetinfo("fw/cv1/stable/texzel-fw-4.1.0.bin").custom["texzel"]
    assert custom["security"] is True and custom["floor"] == "4.1.0"


# ---- signing rules ------------------------------------------------------------------------------------------------


def test_targets_need_the_targets_key(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    file = tmp_path / "texzel-fw-4.1.0.bin"
    file.write_bytes(b"x" * 10)
    s = site.spec()
    repo.stage(s, file)
    with pytest.raises(ReleaseError, match="not signed by a key that root trusts"):
        repo.add_target(s, file, target_base_url=site.base_url + "/targets", signers=[keys.online], now=now())
    # The spare key is listed in root, so it may sign too.
    repo.add_target(s, file, target_base_url=site.base_url + "/targets", signers=[keys.spare], now=now())


def test_refresh_needs_the_online_key(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys)
    with pytest.raises(ReleaseError, match="online key"):
        repo.refresh([keys.targets], now())


def test_refresh_refuses_expired_targets_and_renew_fixes_it(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(100))  # targets lived 90 days
    with pytest.raises(ReleaseError, match="renew --role targets"):
        repo.refresh([keys.online], now())
    repo.renew_targets([keys.targets], now())
    repo.refresh([keys.online], now())
    assert not repo.status(now())["roles"]["targets"]["expired"]


def test_root_can_be_renewed_with_two_keys(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(300))
    state = repo.renew_root([keys.root_b, keys.root_c], now())
    assert state.published and repo.versions("root") == [1, 2]
    assert repo.load("root").signed.expires > now() + days(360)
    repo.renew_targets([keys.targets], now())  # targets lived 90 days, so they expired as well
    repo.refresh([keys.online], now())
    site = serve(repo, keys)
    site.client(tmp_path / "cache").refresh()  # a client that starts at root 1 walks to root 2


def test_a_renewed_root_with_one_key_waits(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys)
    state = repo.renew_root([keys.root_a], now())
    assert not state.published and repo.versions("root") == [1]
    assert state.missing == 1


def test_a_lost_targets_key_is_replaced_through_root(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())
    client_cache = tmp_path / "cache"
    site.client(client_cache).refresh()  # a client that has seen root 1

    # The targets key is stolen. Root (2 keys) drops it and trusts the spare.
    state = repo.rotate("targets", [keys.root_a, keys.root_b], now(), remove=keys.targets.public_key.keyid)
    assert state.published
    assert repo.load("root").signed.roles["targets"].keyids == [keys.spare.public_key.keyid]
    # The stolen key can no longer sign a release.
    with pytest.raises(ReleaseError, match="not signed by a key that root trusts"):
        repo.renew_targets([keys.targets], now())
    # Targets are signed again with the spare, and the client follows root 1 to root 2 and to the new targets.
    repo.renew_targets([keys.spare], now())
    repo.refresh([keys.online], now())
    client = site.client(client_cache)
    client.refresh()
    assert client.get_targetinfo("fw/cv1/stable/texzel-fw-4.1.0.bin") is not None


def test_rotate_refuses_a_role_that_would_have_no_key(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys)
    with pytest.raises(ReleaseError, match="would have 0 keys"):
        repo.rotate("snapshot", [keys.root_a, keys.root_b], now(), remove=keys.online.public_key.keyid)


def test_init_refuses_to_overwrite_a_repository(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys)
    with pytest.raises(ReleaseError, match="already holds a repository"):
        make_repo(repo.path, keys)


def test_init_needs_the_targets_and_online_signers(tmp_path, keys):
    from texzel_updates.repo import Repository

    repo = Repository(tmp_path / "repo")
    with pytest.raises(ReleaseError, match="no signer was given for the targets key"):
        repo.init(
            root_keys=[k.public_key for k in (keys.root_a, keys.root_b, keys.root_c)],
            root_threshold=2,
            targets_keys=[keys.targets.public_key],
            online_key=keys.online.public_key,
            signers=[keys.root_a, keys.root_b],
            now=now(),
        )


# ---- the old snapshots go --------------------------------------------------------------------------------------------


def test_old_snapshots_are_pruned(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys)
    for _ in range(12):
        repo.refresh([keys.online], now())
    assert repo.versions("snapshot") == list(range(6, 14))


# ---- the offline bundle -------------------------------------------------------------------------


def test_a_bundle_verifies_with_no_network(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())
    out = tmp_path / "texzel-updates.tar"
    names = repo.bundle(out)

    with tarfile.open(out) as tar:
        members = tar.getnames()
        manifest = json.load(tar.extractfile("bundle.json"))
        tar.extractall(tmp_path / "unpacked", filter="data")
    assert "metadata/1.root.json" in members and "metadata/timestamp.json" in members
    assert any(m.startswith("targets/fw/cv1/stable/") and m.endswith(".texzel-fw-4.1.0.bin") for m in members)
    assert manifest["targets"] == ["fw/cv1/stable/texzel-fw-4.1.0.bin"] and len(names) == len(members) - 1

    checked = verify_repo(tmp_path / "unpacked", root=tmp_path / "unpacked/metadata/1.root.json")
    assert list(checked.targets) == ["fw/cv1/stable/texzel-fw-4.1.0.bin"]


def test_a_bundle_of_stale_metadata_is_refused(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(9))
    repo.refresh([keys.online], now() - days(9))
    with pytest.raises(ReleaseError, match="expired"):
        repo.bundle(tmp_path / "b.tar")
    assert not (tmp_path / "b.tar").exists()


def test_a_bundle_needs_every_listed_file(tmp_path, keys, serve):
    repo = make_repo(tmp_path / "repo", keys)
    site = serve(repo, keys)
    staged = site.release(tmp_path, "4.1.0")
    repo.refresh([keys.online], now())
    staged.unlink()
    with pytest.raises(ReleaseError, match="not in the output folder|does not verify"):
        repo.bundle(tmp_path / "b.tar")


def test_verify_repo_reports_an_expired_folder(tmp_path, keys):
    repo = make_repo(tmp_path / "repo", keys, at=now() - days(9))
    repo.refresh([keys.online], now() - days(9))
    with pytest.raises(ExpiredMetadataError):
        verify_repo(repo.path, root=repo.metadata_dir / "1.root.json")
