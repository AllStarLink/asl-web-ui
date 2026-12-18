"""This server's own IPv6: the registration server has several IPv6 addresses."""

import asyncio
import errno
import socket

from asl_web_ui import ipv6

ADDRS = ["2001:db8::0", "2001:db8::1", "2001:db8::2"]


def fake_network(monkeypatch, failure: dict[str, int]):
    async def getaddrinfo(host, port, family=0, type=0):
        assert family == socket.AF_INET6
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (a, port, 0, 0)) for a in ADDRS]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    tried = []

    class Writer:
        def get_extra_info(self, name):
            return ("2600:1f18::7%eth0", 40000, 0, 0)

        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def open_connection(addr, port):
        tried.append(addr)
        if addr in failure:
            raise OSError(failure[addr], "failed")
        return None, Writer()
    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    return tried


async def test_no_route_on_every_address_means_no_ipv6(monkeypatch):
    fake_network(monkeypatch, {a: errno.ENETUNREACH for a in ADDRS})
    r = await ipv6.native_ipv6()
    assert r == {"working": False, "address": None, "error": "This server has no IPv6 connection to the internet."}


async def test_refused_names_the_error(monkeypatch):
    fake_network(monkeypatch, {a: errno.ECONNREFUSED for a in ADDRS})
    r = await ipv6.native_ipv6()
    assert not r["working"] and r["error"].endswith("could not be reached over IPv6 (Connection refused).")


async def test_next_address_after_a_failure(monkeypatch):
    tried = fake_network(monkeypatch, {ADDRS[0]: errno.ECONNREFUSED})
    r = await ipv6.native_ipv6()
    assert tried == ADDRS[:2]
    assert r == {"working": True, "address": "2600:1f18::7", "error": None}


def test_registration_family():
    assert ipv6.registration_family("[2001:db8::10]:443", "<Unregistered>") == 6
    assert ipv6.registration_family("198.51.100.10:443", "203.0.113.24:4569") == 4
    assert ipv6.registration_family("register.example:443", "<Unregistered>") is None
