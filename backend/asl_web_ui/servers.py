"""The AllStarLink servers a node registers with and posts status to.

app_rpt 3.11.0 (IPv4/IPv6 dual-stack support) moved registration from
register.allstarlink.org to provision.allstarlink.org and status posting from
stats.allstarlink.org/uhandler to beacon.allstarlink.org. asl3-asterisk-config's
postinst rewrites the files when asl3-asterisk carries app_rpt 3.11.0 or later;
new settings written here follow the same rule so they match.
"""

import os
import subprocess
from dataclasses import dataclass

from asl_web_ui_priv.dahdi import ASTERISK, app_rpt_version

DUAL_STACK_APP_RPT = (3, 11, 0)
DPKG_QUERY = "/usr/bin/dpkg-query"
DPKG_STATUS = "/var/lib/dpkg/status"


@dataclass(frozen=True)
class Servers:
    registration: str  # host in "register => node:password@host"
    statpost_url: str

    @property
    def registration_url(self) -> str:
        return f"https://{self.registration}"


LEGACY = Servers("register.allstarlink.org", "http://stats.allstarlink.org/uhandler")
DUAL_STACK = Servers("provision.allstarlink.org", "https://beacon.allstarlink.org")
# Every registration host, old and new (44Net split routing, auth-check output).
REGISTRATION_HOSTS = (LEGACY.registration, DUAL_STACK.registration)
STATPOST_HOSTS = ("stats.allstarlink.org", "beacon.allstarlink.org")

_cache: tuple[int, tuple[int, int, int] | None] | None = None


def installed_app_rpt() -> tuple[int, int, int] | None:
    """app_rpt's version from the installed asl3-asterisk package; None if not installed.
    Cached until dpkg's status file changes."""
    global _cache
    try:
        stamp = os.stat(DPKG_STATUS).st_mtime_ns
    except OSError:
        stamp = -1
    if _cache is not None and _cache[0] == stamp:
        return _cache[1]
    try:
        proc = subprocess.run([DPKG_QUERY, "--show", "--showformat=${Version}", ASTERISK], capture_output=True,
                              text=True, timeout=10, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        version = app_rpt_version(proc.stdout) if proc.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        version = None
    _cache = (stamp, version)
    return version


def for_app_rpt(version: tuple[int, int, int] | None) -> Servers:
    return DUAL_STACK if version is not None and version >= DUAL_STACK_APP_RPT else LEGACY


def current() -> Servers:
    return for_app_rpt(installed_app_rpt())


def dual_stack_supported() -> bool:
    """Whether the installed app_rpt registers and calls over IPv6 (3.11.0 and later)."""
    version = installed_app_rpt()
    return version is not None and version >= DUAL_STACK_APP_RPT
