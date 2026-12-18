"""Asterisk CLI parsing, the status hub, the events socket and the console."""

import asyncio
import json

import pytest
from aiohttp import DummyCookieJar, WSMsgType

from asl_web_ui import asterisk_cli as cli
from asl_web_ui import config, security
from asl_web_ui.app import create_app
from asl_web_ui.auth.fake import FakeTransport
from asl_web_ui.modules import console, status

# Output captured from asl3 3.10.5 (Asterisk 22.10.1).
CORE_VERSION = "Asterisk 22.10.1+asl3-3.10.5-1.deb13 built by builder @ allstarlink.org on a x86_64 running Linux on 2026-08-29 17:49:54 UTC\n"
RPT_VERSION = "app_rpt version: 3.10.5\n"
UPTIME = "System uptime: 10052\nLast reload: 9000\n"
LOCALNODES = "                         \nNode\n----\n1999\n63001\n\n"
REGISTRATIONS = (
    "Host                                           Username    Perceived                            Refresh  State\n"
    "52.21.169.197:443                              63001       203.0.113.24:4569                        179  Registered\n"
    "52.21.169.197:443                              1234        <Unregistered>                             0  Not Registered\n"
    "2 HTTP registrations.\n"
)
IAX = "Host                                           dnsmgr  Username    Perceived                                      Refresh  State\n0 IAX2 registrations.\n"


def test_parsers():
    assert cli.parse_core_version(CORE_VERSION) == "22.10.1+asl3-3.10.5-1.deb13"
    assert cli.parse_rpt_version(RPT_VERSION) == "3.10.5"
    assert cli.parse_uptime_seconds(UPTIME) == (10052, 9000)
    assert cli.parse_localnodes(LOCALNODES) == ["1999", "63001"]
    regs = cli.parse_rpt_registrations(REGISTRATIONS)
    assert [(r.username, r.state, r.refresh) for r in regs] == [("63001", "Registered", 179), ("1234", "Not Registered", 0)]
    assert cli.parse_iax_registry(IAX) == []


class FakeCLI:
    OUTPUT = {
        "core show version": CORE_VERSION, "rpt show version": RPT_VERSION,
        "core show uptime seconds": UPTIME, "rpt localnodes": LOCALNODES,
        "rpt show registrations": REGISTRATIONS, "iax2 show registry": IAX,
    }

    def __init__(self, down=False):
        self.down = down
        self.output = dict(self.OUTPUT)
        self.calls = []

    async def run(self, command):
        if self.down:
            raise cli.AsteriskUnavailable("Unable to connect to remote asterisk")
        self.calls.append(command)
        return self.output[command]


def unit(state):
    async def unit_state(name):
        return {"ActiveState": state, "SubState": "running", "ActiveEnterTimestamp": "Wed 2026-10-14 15:21:16 EDT"}
    return unit_state


async def test_status_collects_nodes_and_registrations():
    data = await status.StatusHub(FakeCLI(), unit_state=unit("active")).collect(registrations=True)
    assert data["asterisk"]["reachable"] and data["asterisk"]["uptime"] == 10052
    assert data["versions"] == {"asterisk": "22.10.1+asl3-3.10.5-1.deb13", "app_rpt": "3.10.5"}
    assert data["nodes"] == [
        {"node": "1999", "private": True, "registration": None, "families": []},
        {"node": "63001", "private": False, "registration": "Registered",
         "families": [{"family": 4, "state": "Registered"}]},
    ]


# app_rpt 3.11 dual-stack registration: an IPv4 and an IPv6 row per node.
DUAL_STACK = (
    "Host                                             Username    Perceived                                        Refresh State\n"
    "198.51.100.10:443                                63001       203.0.113.24:4569                                     179 Registered\n"
    "[2001:db8::10]:443                               63001       <Unregistered>                                        179 Not Registered\n"
    "2 HTTP registrations.\n"
)


def test_parse_dual_stack_registrations():
    regs = cli.parse_rpt_registrations(DUAL_STACK)
    assert [(r.host, r.username, r.perceived, r.state) for r in regs] == [
        ("198.51.100.10:443", "63001", "203.0.113.24:4569", "Registered"),
        ("[2001:db8::10]:443", "63001", "<Unregistered>", "Not Registered")]


async def test_node_registered_when_any_family_is():
    # An IPv4-only network leaves the IPv6 registration unregistered; the node still is.
    fake = FakeCLI()
    fake.output["rpt show registrations"] = DUAL_STACK
    data = await status.StatusHub(fake, unit_state=unit("active")).collect(registrations=True)
    assert data["nodes"][1] == {"node": "63001", "private": False, "registration": "Registered",
                                "families": [{"family": 4, "state": "Registered"},
                                             {"family": 6, "state": "Not Registered"}]}
    assert len(data["registrations"]) == 2


def test_registration_state():
    rows = [{"username": "2701", "state": "Not Registered"}, {"username": "2701", "state": "Rejected"}]
    assert status.registration_state("2701", rows) == "Rejected"
    assert status.registration_state("2702", rows) is None
    assert status.registration_state("2701", rows + [{"username": "2701", "state": "Registered"}]) == "Registered"


async def test_status_asks_only_for_uptime_once_nodes_are_known():
    fake = FakeCLI()
    hub = status.StatusHub(fake, unit_state=unit("active"))
    await hub.collect(registrations=True)
    fake.calls.clear()
    data = await hub.collect()
    assert fake.calls == ["core show uptime seconds"]
    # Registrations not asked for this round are the last ones collected.
    assert data["nodes"][1]["registration"] == "Registered" and len(data["registrations"]) == 2


async def test_status_fetches_nodes_again_after_restart_or_reload():
    fake = FakeCLI()
    hub = status.StatusHub(fake, unit_state=unit("active"))
    await hub.collect()
    fake.calls.clear()
    fake.output["core show uptime seconds"] = "System uptime: 10052\nLast reload: 5\n"
    await hub.collect()
    assert "rpt localnodes" in fake.calls
    fake.calls.clear()
    fake.output["core show uptime seconds"] = "System uptime: 30\nLast reload: 30\n"
    fake.output["rpt localnodes"] = "Node\n----\n63001\n"
    data = await hub.collect()
    assert "rpt localnodes" in fake.calls and [n["node"] for n in data["nodes"]] == ["63001"]


async def test_snapshot_collects_registrations_when_first_wanted():
    fake = FakeCLI()
    hub = status.StatusHub(fake, unit_state=unit("active"))
    await hub.snapshot()
    assert "rpt show registrations" not in fake.calls
    await hub.snapshot()  # still fresh: no new round
    assert fake.calls.count("core show uptime seconds") == 1
    data = await hub.snapshot(registrations=True)
    assert "rpt show registrations" in fake.calls and len(data["registrations"]) == 2


async def test_status_when_asterisk_stopped():
    data = await status.StatusHub(FakeCLI(down=True), unit_state=unit("inactive")).collect()
    assert data["asterisk"]["state"] == "inactive" and data["nodes"] == [] and data["error"] is None


async def test_status_when_asterisk_unreachable():
    data = await status.StatusHub(FakeCLI(down=True), unit_state=unit("active")).collect()
    assert data["error"] and not data["asterisk"]["reachable"]


@pytest.fixture
async def logged_in(aiohttp_client, monkeypatch):
    monkeypatch.setattr(security, "is_group_member", lambda user, group: True)

    async def connect():
        return FakeTransport()

    app = create_app(
        config.Settings(dev=False),
        auth_connect=connect,
        overrides={status.CLI_KEY: FakeCLI(), status.UNIT_STATE_KEY: unit("active"), console.COMMAND_KEY: ["/bin/cat"]},
    )
    client = await aiohttp_client(app, cookie_jar=DummyCookieJar())
    origin = f"https://{client.server.host}:{client.server.port}"
    base = {"X-Forwarded-Proto": "https", "Origin": origin}
    r = await client.post("/api/v1/auth/login", json={"user": "dev"}, headers=base)
    step = await r.json()
    r = await client.post(f"/api/v1/auth/login/{step['id']}", json={"answer": "dev"}, headers=base)
    cookie = r.cookies["asl_web_ui_session"].value
    return client, {**base, "Cookie": f"asl_web_ui_session={cookie}"}


async def test_events_socket_sends_status(logged_in):
    client, headers = logged_in
    async with client.ws_connect("/api/v1/ws/events", headers=headers) as ws:
        msg = await asyncio.wait_for(ws.receive_json(), 5)
    assert msg["type"] == "status" and msg["data"]["nodes"][1]["node"] == "63001"


async def test_events_socket_registrations_only_when_subscribed(logged_in):
    client, headers = logged_in
    fake = client.app[status.CLI_KEY]
    async with client.ws_connect("/api/v1/ws/events", headers=headers) as ws:
        msg = await asyncio.wait_for(ws.receive_json(), 5)
        assert msg["data"]["registrations"] == [] and "rpt show registrations" not in fake.calls
        await ws.send_json({"type": "subscribe", "topics": ["registrations"]})
        # The poller's first push may come before the reply to the subscribe.
        for _ in range(3):
            msg = await asyncio.wait_for(ws.receive_json(), 5)
            if msg["data"]["registrations"]:
                break
    assert msg["data"]["nodes"][1]["registration"] == "Registered"


async def test_events_socket_topics_in_url(logged_in):
    client, headers = logged_in
    async with client.ws_connect("/api/v1/ws/events?topics=registrations", headers=headers) as ws:
        msg = await asyncio.wait_for(ws.receive_json(), 5)
    assert len(msg["data"]["registrations"]) == 2


async def test_events_socket_requires_login(logged_in):
    client, headers = logged_in
    headers = {k: v for k, v in headers.items() if k != "Cookie"}
    resp = await client.get("/api/v1/ws/events", headers={**headers, "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})
    assert resp.status == 401


async def test_events_socket_refuses_foreign_origin(logged_in):
    client, headers = logged_in
    resp = await client.get("/api/v1/ws/events", headers={**headers, "Origin": "https://evil.example", "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})
    assert resp.status == 403


async def test_console_round_trip(logged_in):
    client, headers = logged_in
    async with client.ws_connect("/api/v1/ws/console", headers=headers) as ws:
        await ws.send_str(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
        await ws.send_str(json.dumps({"type": "input", "data": "rpt stats\n"}))
        seen = b""
        while b"rpt stats" not in seen:
            msg = await asyncio.wait_for(ws.receive(), 5)
            assert msg.type == WSMsgType.BINARY
            seen += msg.data


def test_console_drops_remote_connection_noise():
    # Bytes captured from asl3 3.10.5 (asterisk -rvvv on a pty).
    raw = (b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mRemote UNIX connection\r\n"
           b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mRemote UNIX connection disconnected\r\n"
           b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mLink 2000 connected\r\n")
    assert console.strip_noise(raw) == (
        b"Helium*CLI> \r\x1b[0KHelium*CLI> \r\x1b[0K"
        b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mLink 2000 connected\r\n"
    )


def test_noise_filter_handles_lines_split_across_reads():
    stream = (b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mRemote UNIX connection\r\n"
              b"Helium*CLI> \r\x1b[0K\x1b[1;30m    -- \x1b[0mRemote UNIX connection disconnected\r\n"
              b"Helium*CLI> core show uptime\r\nSystem uptime: 5 minutes\r\nHelium*CLI> ")
    for size in range(1, len(stream) + 1):
        f, out = console.NoiseFilter(), b""
        for i in range(0, len(stream), size):
            out += f.feed(stream[i:i + size])
        out += f.flush()
        assert b"Remote UNIX" not in out, size
        assert out.endswith(b"System uptime: 5 minutes\r\nHelium*CLI> "), size


def test_noise_filter_passes_prompt_and_typing_immediately():
    f = console.NoiseFilter()
    assert f.feed(b"Helium*CLI> ") == b"Helium*CLI> "
    assert f.feed(b"r") == b"r" and f.feed(b"pt") == b"pt"


def test_registration_families():
    rows = [{"username": "2701", "host": "198.51.100.10:443", "perceived": "203.0.113.24:4569", "state": "Registered"},
            {"username": "2701", "host": "[2001:db8::10]:443", "perceived": "<Unregistered>", "state": "Rejected"},
            {"username": "2701", "host": "[2001:db8::11]:443", "perceived": "[2001:db8::5]:4569", "state": "Registered"},
            {"username": "2702", "host": "198.51.100.10:443", "perceived": "<Unregistered>", "state": "Rejected"}]
    assert status.registration_families("2701", rows) == [{"family": 4, "state": "Registered"},
                                                          {"family": 6, "state": "Registered"}]
    assert status.registration_families("2702", rows) == [{"family": 4, "state": "Rejected"}]
    assert status.registration_families("2703", rows) == []
