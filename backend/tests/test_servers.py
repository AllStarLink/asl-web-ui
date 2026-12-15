"""Which AllStarLink servers new settings point at, by app_rpt version."""

import pytest

from asl_web_ui import servers

ORIGINAL = servers.installed_app_rpt  # conftest pins it per test; these tests read the "package"


def test_hosts_by_app_rpt_version():
    assert servers.for_app_rpt(None) == servers.LEGACY
    assert servers.for_app_rpt((3, 10, 8)) == servers.LEGACY
    assert servers.for_app_rpt((3, 11, 0)) == servers.DUAL_STACK
    assert servers.for_app_rpt((4, 0, 0)) == servers.DUAL_STACK
    assert servers.DUAL_STACK.registration_url == "https://provision.allstarlink.org"
    assert servers.DUAL_STACK.statpost_url == "https://beacon.allstarlink.org"
    assert servers.LEGACY.registration_url == "https://register.allstarlink.org"


@pytest.fixture
def dpkg(tmp_path, monkeypatch):
    status = tmp_path / "status"
    status.write_text("")
    query = tmp_path / "dpkg-query"
    monkeypatch.setattr(servers, "DPKG_QUERY", str(query))
    monkeypatch.setattr(servers, "DPKG_STATUS", str(status))
    monkeypatch.setattr(servers, "_cache", None)
    monkeypatch.setattr(servers, "installed_app_rpt", ORIGINAL)

    def install(version: str | None):
        query.write_text(f"#!/bin/sh\nprintf '%s' '{version}'\n" if version else "#!/bin/sh\nexit 1\n")
        query.chmod(0o755)
        servers._cache = None  # as if dpkg's status file had changed
    return install


def test_installed_app_rpt_reads_asl3_asterisk(dpkg):
    dpkg("2:22.12.0+asl3-3.11.0-1.deb13")
    assert servers.installed_app_rpt() == (3, 11, 0)
    assert servers.current() == servers.DUAL_STACK
    dpkg(None)
    assert servers.installed_app_rpt() is None
    assert servers.current() == servers.LEGACY


def test_installed_app_rpt_is_cached_until_dpkg_changes(dpkg, tmp_path):
    dpkg("2:22.9.0+asl3-3.10.0-1.deb13")
    assert servers.installed_app_rpt() == (3, 10, 0)
    (tmp_path / "dpkg-query").write_text("#!/bin/sh\nexit 1\n")
    assert servers.installed_app_rpt() == (3, 10, 0)
