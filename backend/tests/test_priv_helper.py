"""The privileged helper: protocol, polkit check, and each command, on a
temporary root directory (never the real system)."""

import io
import json
import os
import stat
import tarfile
import time
from pathlib import Path
from xml.etree import ElementTree

import pytest

from asl_web_ui_priv import commands, helper


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(commands, "ROOT", str(tmp_path))
    etc = tmp_path / "etc" / "asterisk"
    etc.mkdir(parents=True)
    (etc / "rpt.conf").write_text("[1999]\n")
    (etc / "rpt_http_registrations.conf").write_text("[registrations]\n")
    (etc / "manager.conf").write_text("[admin]\nsecret = old-secret-1234\n")
    (etc / "old.tgz").write_text("not included")
    (tmp_path / "etc" / "allmon3").mkdir()
    (tmp_path / "etc" / "allmon3" / "allmon3.ini").write_text("[1999]\npass=old-secret-1234\n")
    (tmp_path / "var" / "lib" / "asl-web-ui" / "staging").mkdir(parents=True)
    return tmp_path


def run(command, args=None, table=None, allow=True, caller=(1234, 999, 999)):
    out = io.BytesIO()
    request = json.dumps({"op": command, "args": args or {}, "user": "dev"}).encode() + b"\n"
    channel = helper.Channel(io.BytesIO(request), out)
    try:
        helper.handle(channel, caller, is_authorized=lambda c, pid, uid: allow, table=table)
    except helper.RequestError as exc:
        return [{"op": "result", "ok": False, "error": str(exc), "code": exc.code}]
    return [json.loads(line) for line in out.getvalue().splitlines()]


def result(command, args=None, **kw):
    return run(command, args, **kw)[-1]


# ---- protocol and authorization -------------------------------------------------------


def test_unknown_command_and_denied_caller(root):
    assert result("shell.exec")["code"] == "invalid"
    assert result("backup.create", allow=False)["code"] == "denied"
    assert result("backup.create", caller=None)["code"] == "denied"


def test_pkcheck_is_asked_about_the_callers_process(tmp_path):
    log = tmp_path / "args"
    fake = tmp_path / "pkcheck"
    fake.write_text(f'#!/bin/sh\necho "$@" > {log}\nexit 0\n')
    fake.chmod(0o755)
    assert helper.authorized("backup.restore", os.getpid(), os.getuid(), pkcheck=str(fake))
    args = log.read_text().split()
    assert args[:2] == ["--action-id", "org.allstarlink.asl-web-ui.backup-restore"]
    pid, start, uid = args[3].split(",")
    assert pid == str(os.getpid()) and uid == str(os.getuid()) and start.isdigit()
    fake.write_text("#!/bin/sh\nexit 1\n")
    assert not helper.authorized("backup.restore", os.getpid(), os.getuid(), pkcheck=str(fake))


def test_every_command_has_a_polkit_action():
    # pkcheck refuses an action the .policy file does not declare, whatever the rules say (#60).
    policy = Path(__file__).resolve().parents[2] / "conf" / "polkit" / "org.allstarlink.asl-web-ui.policy"
    declared = {a.get("id") for a in ElementTree.parse(policy).getroot().iter("action")}
    assert {helper.action_id(c) for c in commands.COMMANDS} <= declared


def test_start_time_handles_odd_command_names(tmp_path, monkeypatch):
    stat_line = "42 (a) b (c)) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 777 20\n"
    real_open = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: io.StringIO(stat_line) if p == "/proc/42/stat"
                        else real_open(p, *a, **k))
    assert helper.start_time(42) == "777"


# ---- backups --------------------------------------------------------------------------------


def test_create_backup(root):
    res = result("backup.create")
    assert res["ok"]
    name = res["data"]["name"]
    assert name.startswith("ASL_") and name.endswith(".tgz")
    archive = root / "var" / "asl-backups" / name
    assert stat.S_IMODE(archive.stat().st_mode) == 0o640
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "etc/asterisk/rpt.conf" in names and "etc/allmon3/allmon3.ini" in names
    assert "etc/asterisk/old.tgz" not in names  # archives are never nested
    assert (root / "var" / "asl-backups" / "asl-backup-files").exists()
    second = result("backup.create")["data"]["name"]
    assert second != name


def _archive(root, name, members):
    """members: list of (TarInfo, bytes | None)."""
    path = root / "var" / "asl-backups" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return path


def _file(name, data=b"x", mode=0o644):
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(data), mode, int(time.time())
    return info, data


def _special(name, kind, link=""):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return info, None


def test_restore_writes_only_safe_listed_paths(root):
    outside = root / "etc" / "passwd"
    outside.write_text("untouched")
    _archive(root, "ASL_evil.tgz", [
        _file("etc/asterisk/rpt_http_registrations.conf", b"[registrations]\nregister => 2701:pw@x\n"),
        _file("etc/asterisk/rpt.conf", b"[2701]\n", mode=0o4777),
        _file("/etc/passwd", b"root::0:0"),
        _file("etc/asterisk/../passwd", b"root::0:0"),
        _file("etc/passwd", b"root::0:0"),
        _special("etc/asterisk/evil-link", tarfile.SYMTYPE, "/etc/passwd"),
        _special("etc/asterisk/ok-link", tarfile.SYMTYPE, "rpt.conf"),
        _special("etc/asterisk/hard", tarfile.LNKTYPE, "etc/passwd"),
        _special("etc/asterisk/fifo", tarfile.FIFOTYPE),
    ])
    res = result("backup.restore", {"name": "ASL_evil.tgz"})
    assert res["ok"], res
    assert outside.read_text() == "untouched"
    assert (root / "etc" / "asterisk" / "rpt.conf").read_text() == "[2701]\n"
    # set-uid and group/other write dropped
    assert stat.S_IMODE((root / "etc" / "asterisk" / "rpt.conf").stat().st_mode) == 0o755
    assert os.readlink(root / "etc" / "asterisk" / "ok-link") == "rpt.conf"
    for name in ("evil-link", "hard", "fifo"):
        assert not os.path.lexists(root / "etc" / "asterisk" / name)
    reasons = {s["name"]: s["reason"] for s in res["data"]["skipped"]}
    assert reasons["/etc/passwd"] == "absolute path"
    assert reasons["etc/passwd"] == "not in the include list"
    assert reasons["etc/asterisk/evil-link"] == "link points outside the include list"
    assert res["data"]["before"].endswith("_before-restore.tgz")
    assert (root / "var" / "asl-backups" / res["data"]["before"]).exists()


def test_restore_does_not_follow_a_linked_parent(root):
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    (root / "etc" / "asterisk" / "custom").symlink_to(elsewhere)
    _archive(root, "ASL_link.tgz", [
        _file("etc/asterisk/rpt_http_registrations.conf"),
        _file("etc/asterisk/custom/x.conf", b"evil"),
    ])
    res = result("backup.restore", {"name": "ASL_link.tgz"})
    assert not (elsewhere / "x.conf").exists()
    assert {"name": "etc/asterisk/custom/x.conf", "reason": "a parent directory is a link"} in res["data"]["skipped"]


def test_restore_does_not_create_directories_through_a_linked_parent(root):
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    (root / "etc" / "asterisk" / "custom").symlink_to(elsewhere)
    _archive(root, "ASL_parent.tgz", [
        _file("etc/asterisk/rpt_http_registrations.conf"),
        _file("etc/asterisk/custom/new/x.conf"),
    ])
    res = result("backup.restore", {"name": "ASL_parent.tgz"})
    assert res["ok"] and not (elsewhere / "new").exists()
    assert any(s["name"] == "etc/asterisk/custom/new/x.conf" for s in res["data"]["skipped"])


def test_restore_does_not_change_a_linked_directory(root):
    elsewhere = root / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (root / "etc" / "asterisk" / "custom").symlink_to(elsewhere)
    directory = _special("etc/asterisk/custom", tarfile.DIRTYPE)
    directory[0].mode = 0o755
    _archive(root, "ASL_directory.tgz", [
        _file("etc/asterisk/rpt_http_registrations.conf"), directory,
    ])
    before = stat.S_IMODE(elsewhere.stat().st_mode)
    res = result("backup.restore", {"name": "ASL_directory.tgz"})
    assert res["ok"] and stat.S_IMODE(elsewhere.stat().st_mode) == before
    assert any(s["name"] == "etc/asterisk/custom" for s in res["data"]["skipped"])


def test_restore_refuses_non_asl3_archives_and_bad_names(root):
    _archive(root, "ASL_other.tgz", [_file("etc/asterisk/rpt.conf")])
    assert result("backup.restore", {"name": "ASL_other.tgz"})["code"] == "invalid"
    assert result("backup.restore", {"name": "../../etc/passwd"})["code"] == "invalid"
    assert result("backup.restore", {"name": "missing.tgz"})["code"] == "not_found"


class FakeReconfigure:
    calls: list = []
    returncode = 0

    def __init__(self, argv, **kw):
        FakeReconfigure.calls.append(argv)
        self.stdout = io.StringIO("Updating modules.conf\n")

    def wait(self):
        return self.returncode


@pytest.fixture
def reconfigure(root, monkeypatch):
    """asl3-asterisk-config installed; dpkg-reconfigure replaced."""
    info = root / "var" / "lib" / "dpkg" / "info"
    info.mkdir(parents=True)
    (info / "asl3-asterisk-config.list").write_text("/etc/asterisk\n")
    FakeReconfigure.calls, FakeReconfigure.returncode = [], 0
    real = commands.update_config
    monkeypatch.setattr(commands, "update_config", lambda output: real(output, run=FakeReconfigure))
    return FakeReconfigure


def test_restore_updates_the_asterisk_files(root, reconfigure):
    _archive(root, "ASL_u.tgz", [_file("etc/asterisk/rpt_http_registrations.conf")])
    replies = run("backup.restore", {"name": "ASL_u.tgz"})
    assert replies[-1]["data"]["update"] == {"updated": True, "reason": None}
    assert reconfigure.calls == [["/usr/sbin/dpkg-reconfigure", "--frontend=noninteractive", "asl3-asterisk-config"]]
    assert {"op": "output", "text": "Updating modules.conf"} in replies


def test_restore_update_failure_keeps_the_restore(root, reconfigure):
    reconfigure.returncode = 1
    _archive(root, "ASL_f.tgz", [_file("etc/asterisk/rpt_http_registrations.conf", b"restored")])
    res = result("backup.restore", {"name": "ASL_f.tgz"})
    assert res["ok"] and res["data"]["update"]["updated"] is False
    assert "exit code 1" in res["data"]["update"]["reason"]
    assert (root / "etc" / "asterisk" / "rpt_http_registrations.conf").read_text() == "restored"


def test_restore_update_skipped_without_the_package(root):
    _archive(root, "ASL_n.tgz", [_file("etc/asterisk/rpt_http_registrations.conf")])
    update = result("backup.restore", {"name": "ASL_n.tgz"})["data"]["update"]
    assert update == {"updated": False, "reason": "asl3-asterisk-config is not installed."}


def test_restore_update_skipped_when_no_asterisk_file_is_written(root, reconfigure):
    marker = root / "etc" / "asterisk" / "rpt_http_registrations.conf"
    marker.unlink()
    marker.mkdir()
    _archive(root, "ASL_s.tgz", [_file("etc/asterisk/rpt_http_registrations.conf")])
    data = result("backup.restore", {"name": "ASL_s.tgz"})["data"]
    assert data["written"] == 0 and data["update"] == {"updated": False, "reason": None}
    assert reconfigure.calls == []


def test_read_lists_what_would_be_restored(root):
    _archive(root, "ASL_r.tgz", [_file("etc/asterisk/rpt_http_registrations.conf"), _file("etc/shadow")])
    data = result("backup.read", {"name": "ASL_r.tgz"})["data"]
    assert data["files"] == ["etc/asterisk/rpt_http_registrations.conf"] and data["asl3"]
    assert data["skipped"] == [{"name": "etc/shadow", "reason": "not in the include list"}]


def test_delete(root):
    _archive(root, "ASL_d.tgz", [_file("etc/asterisk/rpt_http_registrations.conf")])
    assert result("backup.delete", {"name": "ASL_d.tgz"})["ok"]
    assert not (root / "var" / "asl-backups" / "ASL_d.tgz").exists()
    assert result("backup.delete", {"name": "asl-backup-files"})["code"] == "invalid"


def test_import_from_staging(root):
    staged = root / "var" / "lib" / "asl-web-ui" / "staging" / "abcdefgh12"
    with tarfile.open(staged, "w:gz") as tar:
        info, data = _file("etc/asterisk/rpt_http_registrations.conf")
        tar.addfile(info, io.BytesIO(data))
    res = result("backup.import", {"staged": "abcdefgh12", "name": "ASL_2026-10-01_1200.tgz"})
    assert res["ok"] and res["data"]["name"] == "ASL_2026-10-01_1200.tgz"
    assert not staged.exists()
    bad = root / "var" / "lib" / "asl-web-ui" / "staging" / "zzzzzzzz99"
    bad.write_bytes(b"not a tar")
    assert result("backup.import", {"staged": "zzzzzzzz99", "name": "ASL_x.tgz"})["code"] == "invalid"
    assert result("backup.import", {"staged": "../../etc", "name": "ASL_x.tgz"})["code"] == "invalid"


def test_include_list_round_trip(root):
    first = result("backup.read_include_list")["data"]
    assert first["exists"] is False and "/etc/asterisk" in first["content"]
    res = result("backup.write_include_list", {"content": "/etc/asterisk\n", "expected_hash": first["hash"]})
    assert res["ok"]
    assert result("backup.write_include_list", {"content": "/", "expected_hash": first["hash"]})["code"] == "conflict"


def _set_include_list(content):
    current = result("backup.read_include_list")["data"]
    return result("backup.write_include_list", {"content": content, "expected_hash": current["hash"]})


@pytest.mark.parametrize("entry", [
    "/", "/etc", "/etc/shadow", "etc/shadow", "/etc/asterisk/../shadow", "/etc/asterisk-other", "/etc/allmon3",
    "/etc/asterisk/a/../b", "/etc/asterisk/x /etc/shadow", "/etc/asterisk/$(id)", "# comment\x0b/etc/shadow",
])
def test_include_list_refuses_other_paths(root, entry):
    res = _set_include_list(f"/etc/asterisk\n{entry}\n")
    assert res["code"] == "invalid", entry
    assert not (root / "var" / "asl-backups" / "asl-backup-files").exists()


def test_include_list_keeps_what_the_administrator_added(root):
    path = root / "var" / "asl-backups" / "asl-backup-files"
    path.parent.mkdir(parents=True)
    path.write_text("/etc/asterisk\n/etc/other package.conf\n")
    assert _set_include_list("# mine\n/etc/other package.conf\n/etc/asterisk/custom/\n/etc/sa818.conf\n")["ok"]
    assert _set_include_list("/etc/asterisk\n")["ok"]
    assert _set_include_list("/etc/asterisk\n/etc/other package.conf\n")["code"] == "invalid"  # removed: no longer kept


def test_restore_cannot_widen_the_include_list(root):
    marker = _file("etc/asterisk/rpt_http_registrations.conf")
    name = "var/asl-backups/asl-backup-files"
    for n, member in enumerate([_file(name, b"/etc/asterisk\n/etc/sudoers.d\n"),
                                _special(name, tarfile.SYMTYPE, "/etc/asterisk/list")]):
        _archive(root, f"ASL_w{n}.tgz", [marker, member])
        res = result("backup.restore", {"name": f"ASL_w{n}.tgz"})["data"]
        assert [s["name"] for s in res["skipped"]] == [name]
        assert not (root / name).is_symlink() and "sudoers" not in (root / name).read_text()
    _archive(root, "ASL_ok.tgz", [marker, _file(name, b"/etc/asterisk\n")])
    assert result("backup.restore", {"name": "ASL_ok.tgz"})["data"]["skipped"] == []
    assert (root / name).read_text() == "/etc/asterisk\n"


def test_restore_checks_sa818_conf_as_the_editor_does(root):
    marker = _file("etc/asterisk/rpt_http_registrations.conf")
    name = "etc/sa818.conf"
    for n, member in enumerate([_file(name, b"CURRENT_BAND=VHF\ntouch /tmp/x\n"),
                                _file(name, b"CURRENT_BAND=$(id)\n"),
                                _special(name, tarfile.SYMTYPE, "/etc/asterisk/rpt.conf")]):
        _archive(root, f"ASL_s{n}.tgz", [marker, member])
        res = result("backup.restore", {"name": f"ASL_s{n}.tgz"})["data"]
        assert [s["name"] for s in res["skipped"]] == [name]
        assert not os.path.lexists(root / name)
    good = b"# SA818\nCURRENT_BAND=VHF\n"
    _archive(root, "ASL_s.tgz", [marker, _file(name, good)])
    assert result("backup.restore", {"name": "ASL_s.tgz"})["data"]["skipped"] == []
    assert (root / name).read_bytes() == good


def test_restored_links_cannot_lead_out_through_other_links(root):
    (root / "etc" / "shadow").write_text("secret")
    (root / "etc" / "asterisk" / "out").symlink_to(root / "etc")  # already there, not from the archive
    _archive(root, "ASL_l.tgz", [
        _file("etc/asterisk/rpt_http_registrations.conf"),
        _file("etc/asterisk/a/b/c/x"),
        _special("etc/asterisk/a/b/c/up", tarfile.SYMTYPE, "../../../../asterisk"),
        _special("etc/asterisk/iax.conf", tarfile.SYMTYPE, "a/b/c/up/../shadow"),
        _special("etc/sa818.conf", tarfile.SYMTYPE, "/etc/asterisk/a/b/c/up/../shadow"),
        _special("etc/asterisk/voter.conf", tarfile.SYMTYPE, "out/shadow"),
        _special("etc/asterisk/a/ok", tarfile.SYMTYPE, "../rpt.conf"),
    ])
    res = result("backup.restore", {"name": "ASL_l.tgz"})["data"]
    assert {s["name"] for s in res["skipped"]} == {"etc/asterisk/iax.conf", "etc/sa818.conf", "etc/asterisk/voter.conf"}
    for name in ("etc/asterisk/iax.conf", "etc/sa818.conf", "etc/asterisk/voter.conf"):
        assert not os.path.lexists(root / name)
    assert (root / "etc" / "asterisk" / "a" / "ok").read_text() == "[1999]\n"


def test_backup_does_not_follow_links_out_of_asterisks_directories(root):
    (root / "etc" / "shadow").write_text("secret")
    (root / "etc" / "asterisk" / "link").symlink_to(root / "etc" / "shadow")
    assert _set_include_list("/etc/asterisk/link\n/etc/asterisk/rpt.conf\n")["ok"]
    made = result("backup.create")["data"]
    assert made["skipped"] == ["/etc/asterisk/link"] and made["paths"] == ["/etc/asterisk/rpt.conf"]


def test_backup_follows_a_moved_configuration_directory(root):
    (root / "etc" / "asterisk").rename(root / "moved")
    (root / "etc" / "asterisk").symlink_to(root / "moved")
    assert _set_include_list("/etc/asterisk\n/etc/asterisk/rpt.conf\n")["ok"]
    made = result("backup.create")["data"]
    assert made["skipped"] == [] and made["paths"] == ["/moved", "/moved/rpt.conf"]


# ---- files and ownership ---------------------------------------------------------------------


def test_allmon3_file_read_and_write(root):
    read = result("file.read", {"path": "/etc/allmon3/allmon3.ini"})["data"]
    assert "pass=old-secret-1234" in read["content"]
    res = result("file.write", {"path": "/etc/allmon3/allmon3.ini", "content": "[1999]\npass=new\n",
                                "expected_hash": read["hash"]})
    assert res["ok"]
    assert result("file.write", {"path": "/etc/allmon3/allmon3.ini", "content": "x",
                                 "expected_hash": read["hash"]})["code"] == "conflict"
    assert result("file.read", {"path": "/etc/shadow"})["code"] == "invalid"


def test_other_allmon3_files_are_listed_and_read_only(root):
    allmon3 = root / "etc" / "allmon3"
    (allmon3 / "nginx.conf").write_text("location {}\n")
    (allmon3 / "users").write_text("user|pass\nadmin|$argon2id$hash\n")
    (allmon3 / "link.ini").symlink_to("/etc/passwd")
    listed = result("file.list")["data"]
    assert [e["path"] for e in listed["allmon3"]] == [
        "/etc/allmon3/allmon3.ini", "/etc/allmon3/nginx.conf", "/etc/allmon3/users"]
    assert [e["writable"] for e in listed["allmon3"]] == [True, False, False]
    assert not listed["allmon3"][2]["readable"] and listed["sa818"] is None
    read = result("file.read", {"path": "/etc/allmon3/nginx.conf"})["data"]
    assert read["content"] == "location {}\n"
    assert result("file.write", {"path": "/etc/allmon3/nginx.conf", "content": "x",
                                 "expected_hash": read["hash"]})["code"] == "invalid"
    assert result("file.read", {"path": "/etc/allmon3/users"})["code"] == "invalid"
    assert not result("file.read", {"path": "/etc/allmon3/link.ini"})["ok"]  # not followed
    assert result("file.read", {"path": "/etc/allmon3/../shadow"})["code"] == "invalid"


def test_sa818_conf_is_written_only_when_safe_to_source(root):
    conf = root / "etc" / "sa818.conf"
    conf.write_text("CURRENT_BAND=VHF\n")
    read = result("file.read", {"path": "/etc/sa818.conf"})["data"]
    bad = result("file.write", {"path": "/etc/sa818.conf", "content": "CURRENT_BAND=VHF; reboot\n",
                                "expected_hash": read["hash"]})
    assert bad["code"] == "invalid" and conf.read_text() == "CURRENT_BAND=VHF\n"
    good = "# by hand\nCURRENT_BAND=UHF\nCURRENT_PORT='/dev/ttyUSB0'\n"
    assert result("file.write", {"path": "/etc/sa818.conf", "content": good, "expected_hash": read["hash"]})["ok"]
    assert conf.read_text() == good


def test_fix_ownership_stays_in_etc_asterisk(root):
    assert result("asterisk.fix_ownership", {"path": "rpt.conf"})["ok"]
    assert result("asterisk.fix_ownership", {"path": "../allmon3/allmon3.ini"})["code"] == "invalid"
    (root / "etc" / "asterisk" / "link.conf").symlink_to(root / "etc" / "allmon3" / "allmon3.ini")
    assert result("asterisk.fix_ownership", {"path": "link.conf"})["code"] == "invalid"
    assert result("asterisk.fix_ownership", {"path": "nope.conf"})["code"] == "not_found"


def test_factory_restore_keeps_the_ami_secret(root):
    class FakeApt:
        def __init__(self, argv, **kw):
            assert argv[:2] == ["apt-get", "-y"] and "asl3-asterisk-config" in argv
            (root / "etc" / "asterisk" / "manager.conf").write_text("[admin]\nsecret = make4An1ce-secret\n")
            (root / "etc" / "asterisk" / "rpt.conf.dpkg-old").write_text("old")
            self.stdout = io.StringIO("Reinstalling\n")
            self.returncode = 0

        def wait(self):
            return 0

    lines = []
    res = commands.factory_restore({}, lines.append, run=FakeApt)
    assert "secret = old-secret-1234" in (root / "etc" / "asterisk" / "manager.conf").read_text()
    assert not (root / "etc" / "asterisk" / "rpt.conf.dpkg-old").exists()
    assert "Reinstalling" in lines and res["before"].endswith("_before-factory.tgz")


# ---- DAHDI ------------------------------------------------------------------------------


@pytest.fixture
def apt(monkeypatch):
    """Stand-ins for dpkg-query and apt-get; .calls lists each argv."""
    from asl_web_ui_priv import dahdi

    class Apt:
        calls: list = []
        installed = {"dahdi-dkms": "1:3.4.0-11", "asl3-asterisk": "2:22.8.2+asl3-3.8.3-1.deb12"}
        plan = "Remv dahdi-dkms [1:3.4.0-11]\n"

        def __call__(self, argv, output=None):
            self.calls.append(argv)
            if argv[0] == dahdi.DPKG_QUERY:
                return 0, "".join(f"ii \t{n}\t{v}\n" for n, v in self.installed.items())
            if argv[1] == "-s":
                return 0, self.plan
            if output:
                output("Removing dahdi-dkms (1:3.4.0-11) ...")
            return 0, ""

    fake = Apt()
    fake.calls = []
    monkeypatch.setattr(dahdi, "run", fake)
    return fake


def test_dahdi_remove_only_removes_dahdi_dkms(root, apt):
    replies = run("dahdi.remove")
    assert replies[-1] == {"op": "result", "ok": True, "data": {"removed": ["dahdi-dkms"]}}
    assert {"op": "output", "text": "Removing dahdi-dkms (1:3.4.0-11) ..."} in replies
    assert apt.calls[-1][-3:] == ["-y", "remove", "dahdi-dkms"]

    apt.calls.clear()
    apt.plan = "Remv dahdi-dkms [1:3.4.0-11]\nRemv asl3 [3.16]\n"
    res = result("dahdi.remove")
    assert res["code"] == "conflict" and "asl3" in res["error"]
    assert not any("-y" in argv for argv in apt.calls)


def test_dahdi_stays_while_something_uses_it(root, apt):
    from asl_web_ui_priv import dahdi

    apt.installed = {"asl3-asterisk": "2:22.8.2+asl3-3.8.3-1.deb12"}
    assert result("dahdi.remove")["code"] == "not_found"
    apt.installed = {"dahdi-dkms": "1:3.4.0-11", "asl3-asterisk": "2:22.5.1+asl3-3.6.4-1.deb12"}
    assert "still uses DAHDI" in result("dahdi.remove")["error"]
    apt.installed["asl3-asterisk"] = "2:22.9.0+asl3-3.10.0-1.deb13"
    (root / "etc" / "asterisk" / "rpt.conf").write_text(
        "[1999]\n;rxchannel = DAHDI/pseudo\nrxchannel = DAHDI/1 ; a telephony board\n")
    assert "rpt.conf still uses DAHDI/1" in result("dahdi.remove")["error"]
    (root / "etc" / "asterisk" / "rpt.conf").write_text("[1999]\nrxchannel = Local/pseudo\n")
    (root / "proc" / "dahdi" / "1").mkdir(parents=True)
    assert "span 1" in result("dahdi.remove")["error"]
    assert not any("-y" in argv for argv in apt.calls)
    assert dahdi.app_rpt_version("22.8.2+asl3-3.8.3-1") == (3, 8, 3) and dahdi.app_rpt_version("1.0") is None


def test_apt_update(root, apt):
    replies = run("apt.update")
    assert replies[-1] == {"op": "result", "ok": True, "data": {"updated": True}}
    assert apt.calls == [[commands.dahdi.APT_GET, "update"]]
