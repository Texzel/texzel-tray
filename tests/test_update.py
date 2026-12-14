"""The tray update, in pieces: version compare, the signed list (TUF) and the refusals that must leave the old install as it was.
The repositories are real: signed by the real release tool (vendor/texzel-updates) with keys made for the test, served by a local stub server. The wheels are
real builds of this tree. No test reads a real key."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from texzel_tray import tufclient, update, versions
from texzel_tray.tufclient import Compat
from texzel_tray.update import CheckResult, Release, Updater, UpdateRefused
from tests.support.tufsite import TufSite, days, utc_now

INSTALLED = "0.1.0"


@pytest.fixture
def site(tmp_path):
    s = TufSite(tmp_path / "site")
    yield s
    s.close()


@pytest.fixture
def wheel(wheel_for):
    return wheel_for("0.2.0")


@pytest.fixture
def blob(tmp_path):
    """A small file that stands in for a wheel where the test only reads the list."""
    f = tmp_path / "blob.whl"
    f.write_bytes(b"not a real wheel")
    return f


def make_updater(tmp_path, site, **kw) -> Updater:
    mirrors = kw.pop("mirrors", [site.url])
    kw.setdefault("installed", INSTALLED)
    kw.setdefault("trusted_root", site.root_file)
    return Updater(tmp_path / "home", mirrors, root=tmp_path / "root", **kw)


def target_url(site: TufSite, path: str) -> str:
    """The path under which the server serves a target: its hash name, as consistent snapshots say."""
    folder, _, name = path.rpartition("/")
    return "/targets/" + next((site.repo.targets_dir / folder).glob(f"*.{name}")).relative_to(site.repo.targets_dir).as_posix()


# ---------------------------------------------------------------- versions


@pytest.mark.parametrize("text,expected", [("v0.2.10", [0, 2, 10]), ("1.0", [1, 0]), ("V3", [3]), ("1.2rc1", [1, 2]), ("nonsense", []), ("", [])])
def test_parse_version(text, expected):
    assert update.parse_version(text) == expected


@pytest.mark.parametrize("a,b,newer", [("0.2.0", "0.1.0", True), ("0.10.0", "0.9.0", True), ("0.1.0", "0.1.0", False), ("0.1", "0.1.0", False), ("0.0.9", "0.1.0", False), ("1.0.0", "0.99.9", True)])
def test_versions_compare_as_lists_of_numbers(a, b, newer):
    assert update.is_newer(a, b) is newer


@pytest.mark.parametrize("a,b,newer", [("0.2.0", "0.2.0-beta.1", True), ("0.2.0-beta.2", "0.2.0-beta.1", True), ("0.2.0-beta.1", "0.2.0-dev.9", True), ("0.2.0-beta.1", "0.1.9", True),
                                       ("0.2.0b2", "0.2.0-beta.1", True), ("0.2.0-beta.1", "0.2.0", False), ("0.2.0b1", "0.2.0-beta.1", False)])
def test_a_beta_comes_before_its_release_and_both_spellings_agree(a, b, newer):
    assert update.is_newer(a, b) is newer
    assert versions.same_version("0.2.0b1", "0.2.0-beta.1") and versions.pep440("0.2.0-beta.1") == "0.2.0b1" and versions.pep440("0.2.0") == "0.2.0"


def test_the_channel_of_a_version_and_the_tests_of_a_requires_field():
    assert [versions.channel_of(v) for v in ("1.2.3", "1.2.3-beta.4", "1.2.3-dev.1", "1.2", "1.2.3b4")] == ["stable", "beta", "dev", None, None]
    assert versions.satisfies("1.3", ">=1.2") and versions.satisfies("1.2", ">=1.2") and not versions.satisfies("1.1", ">=1.2") and versions.satisfies("1.2.0", "1.2")
    assert not versions.satisfies("1.3", "latest") and not versions.satisfies("x", ">=1")


# ---------------------------------------------------------------- the signed list


def test_the_newest_release_wins_and_ten_is_newer_than_nine(site, blob, tmp_path):
    site.release(blob, "0.9.0")
    site.release(blob, "0.10.0")
    site.release(blob, "0.2.0")
    res = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c")
    assert res.status == "available" and res.release.version == "0.10.0" and res.release.target_path == "tray/stable/texzel_tray-0.10.0-py3-none-any.whl"
    assert res.release.url == f"{site.url}/rel/v0.10.0" and res.release.channel == "stable" and res.release.security is False


def test_the_custom_fields_are_read_and_a_security_release_says_so(site, blob, tmp_path):
    site.release(blob, "0.2.0", security=True, requires={"proto": 1, "server_api": ">=1.2"})
    rel = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c").release
    assert rel.security is True and rel.requires == {"proto": 1, "server_api": ">=1.2"} and rel.released == utc_now().date().isoformat()


def test_stable_never_takes_a_beta_and_beta_takes_the_highest_of_both(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    site.release(blob, "0.3.0-beta.1", channel="beta")
    root = site.root_file.read_bytes()
    stable = update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "s")
    assert stable.release.version == "0.2.0"
    beta = update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "b", channel="beta")
    assert beta.release.version == "0.3.0-beta.1" and beta.release.local_name == "texzel_tray-0.3.0b1-py3-none-any.whl"
    site.release(blob, "0.3.0")  # the release itself beats its own beta
    assert update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "b", channel="beta").release.version == "0.3.0"
    # a beta install is not offered the same beta again, but is offered the release
    assert update.fetch_check([site.url], "0.3.0b1", root=root, cache=tmp_path / "b", channel="beta").release.version == "0.3.0"


def test_a_beta_only_repository_offers_nothing_on_stable(site, blob, tmp_path):
    site.release(blob, "0.3.0-beta.1", channel="beta")
    res = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c")
    assert res.status == "current" and res.release is None


def test_other_parts_and_other_files_are_passed_over(site, blob, tmp_path):
    from texzel_updates.custom import TargetSpec
    from tests.support.tufsite import COMMIT

    for part, name, extra in (("server", "texzel-server-9.0.0.tar.gz", {}), ("app", "texzel-9.0.0.apk", {}), ("tray", "texzel_tray-9.0.0-requirements.txt", {})):
        local = tmp_path / name
        local.write_bytes(b"x")
        spec = TargetSpec(part=part, version="9.0.0", channel="stable", commit=COMMIT, **extra)
        site.repo.stage(spec, local)
        site.repo.add_target(spec, local, target_base_url=site.url + "/targets", signers=[site.keys.targets], now=utc_now())
    site.refresh()
    assert update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c").status == "current"


def test_a_release_that_needs_another_server_is_held_back_and_says_why(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    site.release(blob, "0.3.0", requires={"proto": 2, "server_api": ">=2.0"})
    root = site.root_file.read_bytes()
    res = update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "c", compat=Compat(server_api="1.5", protos=(1,)))
    assert res.status == "available" and res.release.version == "0.2.0"
    held = update.fetch_check([site.url], "0.2.0", root=root, cache=tmp_path / "c", compat=Compat(server_api="1.5", protos=(1,)))
    assert held.status == "current" and held.reason == "Version 0.3.0 is not offered yet: it speaks wire protocol 2, which your server does not."
    assert update.fetch_check([site.url], "0.2.0", root=root, cache=tmp_path / "c", compat=Compat(server_api="1.5", protos=(1, 2))).reason.endswith("it needs server API >=2.0, and your server has 1.5.")
    assert update.fetch_check([site.url], "0.2.0", root=root, cache=tmp_path / "c", compat=Compat(server_api="2.1", protos=(1, 2))).release.version == "0.3.0"
    assert update.fetch_check([site.url], "0.2.0", root=root, cache=tmp_path / "c").release.version == "0.3.0"  # nothing is known of the server: nothing is held back


def test_nothing_new_when_the_newest_is_not_newer(site, blob, tmp_path):
    site.release(blob, "0.1.0")
    assert update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c").status == "current"


def test_an_empty_mirror_list_makes_no_network_call(site, tmp_path):
    u = Updater(tmp_path / "home", [], installed=INSTALLED)
    res = u.check(force=True)
    assert res.status == "off" and site.hits == []


def test_errors_never_raise(site, blob, tmp_path):
    root = site.root_file.read_bytes()
    assert update.fetch_check(["http://127.0.0.1:9"], INSTALLED, root=root, cache=tmp_path / "c").reason == "Could not reach the update server."
    assert update.fetch_check([site.url + "/nothing-here"], INSTALLED, root=root, cache=tmp_path / "c").reason == "The update server does not have what the tray asked for."
    site.down = True
    assert update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "c").reason == "The update server answered with an error."
    site.down = False
    site.replace["/metadata/timestamp.json"] = b"this is not json"
    assert "not valid" in update.fetch_check([site.url], INSTALLED, root=root, cache=tmp_path / "c").reason


def test_a_slow_server_is_a_reason_in_words(tmp_path):
    import socket

    quiet = socket.socket()
    quiet.bind(("127.0.0.1", 0))
    quiet.listen(5)  # takes the connection and never answers
    try:
        res = update.fetch_check([f"http://127.0.0.1:{quiet.getsockname()[1]}"], INSTALLED, root=TufSite(tmp_path / "x").root_file.read_bytes(), cache=tmp_path / "c", timeout=0.3)
    finally:
        quiet.close()
    assert res.status == "error" and res.reason == "The update server did not answer in time."


def test_one_check_a_day_unless_asked(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    now = [1_000_000.0]
    u = make_updater(tmp_path, site, clock=lambda: now[0])
    assert u.check().status == "available"
    hits = len(site.hits)
    assert hits > 0
    assert u.check().status == "available" and len(site.hits) == hits  # the answer from the state file
    assert u.check(force=True).status == "available" and len(site.hits) > hits
    hits = len(site.hits)
    now[0] += 25 * 3600
    u.check()
    assert len(site.hits) > hits
    s = update.summary(u.home, INSTALLED)
    assert s["update_available"] and s["update_version"] == "0.2.0" and s["update_checked_at"] == now[0] and s["update_url"].endswith("/rel/v0.2.0")


def test_a_failed_check_is_not_cached_as_done(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    site.down = True
    u = make_updater(tmp_path, site)
    assert u.check().status == "error" and update.summary(u.home, INSTALLED)["update_error"] == "The update server answered with an error."
    site.down = False
    assert u.check().status == "available"
    assert update.summary(u.home, INSTALLED)["update_error"] == ""


# ---------------------------------------------------------------- the checks of TUF: what the tray refuses


def test_a_list_signed_by_other_keys_is_refused(site, blob, tmp_path):
    attacker = TufSite(tmp_path / "attacker")
    try:
        attacker.release(blob, "9.9.9")
        res = update.fetch_check([attacker.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c")  # the tray trusts the root of `site`
    finally:
        attacker.close()
    assert res.status == "error" and res.reason == "The update list is not signed by the keys this tray trusts."


def test_a_forged_target_is_refused_in_the_download_and_nothing_is_installed(site, wheel, tmp_path):
    path = site.release(wheel, "0.2.0")
    site.replace[target_url(site, path)] = wheel.read_bytes() + b"tampered"
    root, home = tmp_path / "root", tmp_path / "home"
    res = make_updater(tmp_path, site).apply()
    assert res.status == "refused" and res.version == INSTALLED and res.reason == "The file does not match the signed list. The file may be damaged or changed. The tray installed nothing."
    assert not root.exists() and "previous" not in update.load_state(home) and not (home / "update.lock").exists()


def test_a_forged_target_of_the_same_length_is_refused_too(site, wheel, tmp_path):
    path = site.release(wheel, "0.2.0")
    data = bytearray(wheel.read_bytes())
    data[-1] ^= 1  # one flipped bit: the length is the same, the hash is not
    site.replace[target_url(site, path)] = bytes(data)
    res = make_updater(tmp_path, site).apply()
    assert res.status == "refused" and "does not match the signed list" in res.reason


def test_a_list_that_goes_back_is_refused(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    old_timestamp = (site.repo.metadata_dir / "timestamp.json").read_bytes()
    u = make_updater(tmp_path, site)
    assert u.check(force=True).release.version == "0.2.0"
    site.release(blob, "0.3.0")
    assert u.check(force=True).release.version == "0.3.0"  # the tray has now seen the newer list
    site.replace["/metadata/timestamp.json"] = old_timestamp  # a server that serves the older list again, to hide 0.3.0 (a rollback attack)
    res = u.check(force=True)
    assert res.status == "error" and res.reason == "The signed update list went back to an older version. The tray offers nothing from it."


def test_an_older_targets_list_under_the_new_name_is_refused(site, blob, tmp_path):
    site.release(blob, "0.2.0")
    site.release(blob, "0.3.0")
    newer = site.repo.versions("targets")[-1]
    site.replace[f"/metadata/{newer}.targets.json"] = (site.repo.metadata_dir / f"{newer - 1}.targets.json").read_bytes()  # the list without 0.3.0, as if it were the newest
    res = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "fresh")
    assert res.status == "error" and "went back to an older version" in res.reason


def test_a_frozen_list_is_refused_and_a_fresh_one_is_not(tmp_path, blob):
    frozen = TufSite(tmp_path / "frozen", at=utc_now() - days(10))  # signed 10 days ago and never refreshed since: the timestamp lived 7 days
    fresh = TufSite(tmp_path / "fresh", at=utc_now() - days(6))
    try:
        frozen.release(blob, "0.2.0")
        fresh.release(blob, "0.2.0")
        res = update.fetch_check([frozen.url], INSTALLED, root=frozen.root_file.read_bytes(), cache=tmp_path / "c1")
        assert res.status == "error" and res.reason.startswith("The signed update list has run out of time")
        assert update.fetch_check([fresh.url], INSTALLED, root=fresh.root_file.read_bytes(), cache=tmp_path / "c2").status == "available"
    finally:
        frozen.close()
        fresh.close()


def test_a_frozen_list_cannot_be_installed(tmp_path, wheel):
    frozen = TufSite(tmp_path / "frozen", at=utc_now() - days(10))
    try:
        frozen.release(wheel, "0.2.0")
        res = make_updater(tmp_path, frozen).apply()
    finally:
        frozen.close()
    assert res.status == "failed" and "run out of time" in res.reason and not (tmp_path / "root").exists()


def test_the_next_mirror_is_tried_when_one_is_down(tmp_path, blob):
    first, second = TufSite(tmp_path / "one"), TufSite(tmp_path / "two")
    try:
        second.release(blob, "0.2.0")
        first.down = True
        res = update.fetch_check([first.url, second.url], INSTALLED, root=second.root_file.read_bytes(), cache=tmp_path / "c")  # one list, on two servers
        assert res.status == "available" and first.hits and second.hits
    finally:
        first.close()
        second.close()


def test_the_next_mirror_is_tried_for_the_file_too(tmp_path, wheel):
    site = TufSite(tmp_path / "site")
    try:
        path = site.release(wheel, "0.2.0")
        down = TufSite(tmp_path / "down")
        down.down = True
        rel = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c").release
        got = tufclient.download(["http://127.0.0.1:9", down.url, site.url], site.root_file.read_bytes(), tmp_path / "c", rel, tmp_path / "dl" / rel.local_name, 5)
        assert got.read_bytes() == wheel.read_bytes() and path == rel.target_path
        down.close()
    finally:
        site.close()


def test_a_mirror_that_lies_is_passed_over_when_another_tells_the_truth(tmp_path, blob):
    good, liar = TufSite(tmp_path / "good"), TufSite(tmp_path / "liar")
    try:
        good.release(blob, "0.2.0")
        liar.replace["/metadata/timestamp.json"] = b"{}"
        res = update.fetch_check([liar.url, good.url], INSTALLED, root=good.root_file.read_bytes(), cache=tmp_path / "c")
        assert res.status == "available"
        # with only the liar, the refusal is what the owner reads, not "unreachable"
        res = update.fetch_check(["http://127.0.0.1:9", liar.url], INSTALLED, root=good.root_file.read_bytes(), cache=tmp_path / "c2")
        assert res.status == "error" and res.reason != "Could not reach the update server."
    finally:
        good.close()
        liar.close()


def test_all_mirrors_down_is_one_reason_in_words(tmp_path, blob):
    a, b = TufSite(tmp_path / "a"), TufSite(tmp_path / "b")
    try:
        a.down = b.down = True
        res = update.fetch_check([a.url, b.url], INSTALLED, root=a.root_file.read_bytes(), cache=tmp_path / "c")
        assert res.status == "error" and res.reason == "The update server answered with an error." and a.hits and b.hits
    finally:
        a.close()
        b.close()


# ---------------------------------------------------------------- the trusted root


def test_the_root_that_ships_is_the_texzel_root_and_trusts_no_other_repository(site, blob, tmp_path):
    from tuf.api.metadata import Metadata, Root

    shipped = update.load_trusted_root(update.ROOT_FILE)
    md = Metadata[Root].from_bytes(shipped)
    root = md.signed
    assert root.version == 1 and root.roles["root"].threshold == 2 and len(root.roles["root"].keyids) == 3
    assert len(root.roles["targets"].keyids) == 2 and not (update.ROOT_FILE.parent / "update_root.NOTE.txt").exists()
    root.verify_delegate(Root.type, md.signed_bytes, md.signatures)  # signed by 2 of its own 3 root keys (the key ceremony of 2026-12-11)
    site.release(blob, "0.2.0")
    res = update.fetch_check([site.url], INSTALLED, root=shipped, cache=tmp_path / "c")
    assert res.status == "error" and "not signed by the keys this tray trusts" in res.reason  # a repository signed by other keys is refused


def test_a_bad_or_missing_root_fails_closed(tmp_path, site, blob, monkeypatch):
    monkeypatch.delenv(update.KEY_ENV, raising=False)
    for bad in ("not a root", b"{}", tmp_path / "missing.json", b"", site.repo.metadata_dir / "timestamp.json"):
        with pytest.raises(UpdateRefused, match="no trusted root file"):
            update.load_trusted_root(bad)
    site.release(blob, "0.2.0")
    res = make_updater(tmp_path, site, trusted_root=tmp_path / "missing.json").check(force=True)
    assert res.status == "error" and res.reason == "This tray has no trusted root file, so it cannot check an update."


def test_the_environment_variable_points_at_a_root_file(site, monkeypatch, tmp_path):
    monkeypatch.setenv(update.KEY_ENV, str(site.root_file))
    assert update.load_trusted_root() == site.root_file.read_bytes()
    assert update.load_trusted_root(site.root_file.read_text()) == site.root_file.read_bytes()  # the text itself works too


# ---------------------------------------------------------------- the wheel itself


def test_a_good_wheel_passes_and_gives_its_lock(wheel, site, tmp_path):
    site.release(wheel, "0.2.0")
    rel = update.fetch_check([site.url], INSTALLED, root=site.root_file.read_bytes(), cache=tmp_path / "c").release
    assert update.verify_wheel(rel, wheel, INSTALLED).startswith("# no dependencies")
    assert not update.lock_requirements("# only a comment\n\n") and update.lock_requirements("# c\nhttpx==0.28.1 --hash=sha256:" + "0" * 64 + "\n")


def test_a_wheel_without_a_lock_a_wrong_version_or_an_older_one_is_refused(wheel_for, site, tmp_path):
    rel = Release("0.2.0", "", "texzel_tray-0.2.0-py3-none-any.whl", "tray/stable/x")
    with pytest.raises(UpdateRefused, match="no locked list of dependencies"):
        update.verify_wheel(rel, wheel_for("0.2.0", "nolock", lock=None), INSTALLED)
    with pytest.raises(UpdateRefused, match="says it is version 0.0.9, but the release says version 0.2.0"):
        update.verify_wheel(rel, wheel_for("0.0.9"), INSTALLED)
    with pytest.raises(UpdateRefused, match="not newer than the version you have"):
        update.verify_wheel(rel, wheel_for("0.2.0"), "0.2.0")
    junk = tmp_path / "junk.whl"
    junk.write_bytes(b"x")
    with pytest.raises(UpdateRefused, match="not a valid wheel"):
        update.verify_wheel(rel, junk, INSTALLED)


# ---------------------------------------------------------------- a refused update leaves the old install as it was


def old_install(tmp_path):
    root = tmp_path / "root"
    v = root / "versions" / "0.1.0"
    (v / "bin").mkdir(parents=True)
    (v / "marker").write_text("old")
    os.symlink(v, root / "current")
    return root, v


@pytest.mark.parametrize("case", ["forged", "no_lock", "wrong_version", "wrong_root", "no_root", "gone"])
def test_a_refusal_changes_nothing(site, wheel_for, tmp_path, case, monkeypatch):
    monkeypatch.delenv(update.KEY_ENV, raising=False)
    wheel = wheel_for("0.2.0")
    if case == "no_lock":
        wheel = wheel_for("0.2.0", "nolock", lock=None)
    version = "0.3.0" if case == "wrong_version" else "0.2.0"  # the file holds 0.2.0 and the signed list says 0.3.0
    path = site.release(wheel, version)
    if case == "forged":
        site.replace[target_url(site, path)] = wheel.read_bytes() + b"x"
    if case == "gone":
        (site.repo.targets_dir / Path(target_url(site, path).removeprefix("/targets/"))).unlink()
    root, v = old_install(tmp_path)
    kw = {"trusted_root": TufSite(tmp_path / "other").root_file} if case == "wrong_root" else ({"trusted_root": tmp_path / "missing.json"} if case == "no_root" else {})
    u = make_updater(tmp_path, site, **kw)
    before = sorted(p.name for p in root.rglob("*"))
    res = u.apply()
    expected = "failed" if case in ("wrong_root", "no_root") else "refused"  # a list that cannot be trusted is no check at all
    assert res.status == expected and res.version == INSTALLED, res
    if expected == "refused":
        assert res.reason.endswith("The tray installed nothing.")
    assert os.path.realpath(root / "current") == str(v) and (v / "marker").read_text() == "old"
    assert sorted(p.name for p in root.rglob("*")) == before  # no new environment, no pointer file left over
    assert "previous" not in update.load_state(u.home) and not (u.home / "update.lock").exists()


# ---------------------------------------------------------------- the command


def run_cli(tmp_path, site, capsys, *, mirrors=None, **kw):
    args = dict(check_only=False, yes=False, rollback=False, as_json=True, trusted_root=site.root_file, root=tmp_path / "root", installed=INSTALLED)
    args.update(kw)
    code = update.cli_update(tmp_path / "home", [site.url] if mirrors is None else mirrors, args.pop("check_only"), args.pop("yes"), args.pop("rollback"), args.pop("as_json"), **args)
    return code, capsys.readouterr()


def test_the_command_exit_codes(site, blob, tmp_path, capsys):
    code, out = run_cli(tmp_path, site, capsys, check_only=True)
    assert code == update.EXIT_OK and json.loads(out.out)["status"] == "current"
    site.release(blob, "0.2.0")
    code, out = run_cli(tmp_path, site, capsys, check_only=True)
    body = json.loads(out.out)
    assert code == update.EXIT_AVAILABLE and body["status"] == "available" and body["release"]["version"] == "0.2.0" and body["exit_code"] == 10
    code, out = run_cli(tmp_path, site, capsys)  # no --yes, and no terminal
    assert code == update.EXIT_NOT_CONFIRMED and json.loads(out.out)["status"] == "not_confirmed"
    code, out = run_cli(tmp_path, site, capsys, mirrors=[], check_only=True)
    assert code == update.EXIT_NO_CHECK
    code, out = run_cli(tmp_path, site, capsys, mirrors=["http://127.0.0.1:9"], check_only=True)
    assert code == update.EXIT_NO_CHECK and json.loads(out.out)["reason"] == "Could not reach the update server."
    code, out = run_cli(tmp_path, site, capsys, rollback=True)
    assert code == update.EXIT_REFUSED and json.loads(out.out)["reason"] == "There is no earlier version to go back to."


def test_the_command_takes_a_channel(site, blob, tmp_path, capsys):
    site.release(blob, "0.3.0-beta.1", channel="beta")
    assert run_cli(tmp_path, site, capsys, check_only=True)[0] == update.EXIT_OK
    code, out = run_cli(tmp_path, site, capsys, check_only=True, channel="beta")
    assert code == update.EXIT_AVAILABLE and json.loads(out.out)["release"]["version"] == "0.3.0-beta.1"


def test_the_plain_words_output_has_no_dashes_and_short_sentences(site, blob, tmp_path, capsys):
    site.release(blob, "0.2.0")
    code, out = run_cli(tmp_path, site, capsys, check_only=True, as_json=False)
    assert out.out.splitlines()[0] == "Version 0.2.0 is ready. You have version 0.1.0."
    assert " - " not in out.out and "—" not in out.out
    assert isinstance(CheckResult("current", "1").to_dict(), dict)
