"""AllStarLink over IPv6 (app_rpt 3.11+): addresses and this server's own IPv6.

app_rpt registers, calls and takes calls over IPv6 when chan_iax2 listens on
IPv6 (an IPv6 bindaddr in iax.conf; nodes/planner.py set_ipv6). With
register_dual_stack it then has one registration per address family; without
an IPv6 binding the IPv6 registration is not attempted at all (it is not even
listed by "rpt show registrations").
"""

import asyncio
import errno
import ipaddress
import os
import socket

from . import servers

# connect() errors that mean "no IPv6 route", not "the server did not answer"
NO_ROUTE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}


def address_ip(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address in "1.2.3.4:4569", "[2001:db8::1]:4569" or a bare address."""
    host = address
    if address.startswith("["):
        host = address[1:].partition("]")[0]
    elif address.count(":") == 1:
        host = address.partition(":")[0]
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def address_family(address: str) -> int | None:
    ip = address_ip(address)
    return ip.version if ip is not None else None


def registration_family(host: str, perceived: str) -> int | None:
    """A registration row's address family. app_rpt always fills in the
    server's address (an unregistered row's perceived one is "<Unregistered>")."""
    return address_family(host) or address_family(perceived)


class _Unreachable(Exception):
    def __init__(self, errors: list[OSError]):
        super().__init__(errors)
        self.errors = errors


async def _connect_ipv6(host: str, port: int) -> asyncio.StreamWriter:
    """Connect to each of host's IPv6 addresses in turn. asyncio's own
    open_connection(host) folds several failures into one OSError without an
    errno, which hides "no route" (the registration server has three)."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=socket.AF_INET6,
                                                         type=socket.SOCK_STREAM)
    errors: list[OSError] = []
    for *_, sockaddr in infos:
        try:
            _, writer = await asyncio.open_connection(sockaddr[0], port)
            return writer
        except OSError as exc:
            errors.append(exc)
    raise _Unreachable(errors or [OSError(errno.EHOSTUNREACH, "no address")])


async def native_ipv6() -> dict:
    """Whether this server reaches AllStarLink over IPv6 from a global address
    of its own (a TCP connection to the registration server, which has IPv6
    addresses). 44Net Connect's tunnel is IPv4 only, so this is the native
    connection there too."""
    host = servers.DUAL_STACK.registration
    try:
        writer = await asyncio.wait_for(_connect_ipv6(host, 443), 8)
    except socket.gaierror:
        return {"working": False, "address": None, "error": f"{host} could not be looked up for IPv6."}
    except asyncio.TimeoutError:
        return {"working": False, "address": None, "error": f"{host} did not answer over IPv6."}
    except _Unreachable as exc:
        if all(e.errno in NO_ROUTE for e in exc.errors):
            return {"working": False, "address": None, "error": "This server has no IPv6 connection to the internet."}
        first = exc.errors[0]
        return {"working": False, "address": None,
                "error": f"{host} could not be reached over IPv6 "
                         f"({os.strerror(first.errno) if first.errno else first.__class__.__name__})."}
    address = str(writer.get_extra_info("sockname")[0]).partition("%")[0]
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    if not ipaddress.ip_address(address).is_global:
        return {"working": False, "address": address,
                "error": "This server reaches the internet over IPv6 from a private address (NAT66), so other "
                         "nodes cannot reach it there."}
    return {"working": True, "address": address, "error": None}
