"""Nodes API: listing, planning and applying node changes, access lists, Asterisk control.

The node operations themselves are checked against node-setup in
tests/parity; these tests cover the HTTP layer on a small configuration.
"""

import os
import stat

import pytest
from aiohttp import DummyCookieJar

from asl_web_ui import config, security
from asl_web_ui.app import create_app
from asl_web_ui.auth.fake import FakeTransport
from asl_web_ui.modules import control, status
from test_asterisk import FakeCLI, unit

FILES = {
    "rpt.conf": """[general]

[nodes]
1999 = radio@127.0.0.1/1999,NONE

[node-main](!)
rxchannel = Local/pseudo
duplex = 2
hangtime = 2000
idrecording = |iNOTSET
events = events
functions = functions
morse = morse
telemetry = telemetry
wait_times = wait-times

[functions-main](!)
[functions](functions-main)
[telemetry-main](!)
[telemetry](telemetry-main)
[morse-main](!)
[morse](morse-main)
[wait-times-main](!)
[wait-times](wait-times-main)
[events-main](!)
[events](events-main)

[1999](node-main)
rxchannel = SimpleUSB/1999      ; SimpleUSB
""",
    "rpt_http_registrations.conf": "[general]\n\n[registrations]\nregister => 1234:abcdef@register.allstarlink.org\n",
    "iax.conf": "[general]\n;register => 1999:12345@register.allstarlink.org\nbindport = 4569\n",
    "modules.conf": "[modules]\nautoload = no\nload = chan_simpleusb.so\nnoload = chan_usbradio.so\n"
                    "require = res_rpt_http_registrations.so  ; RPT HTTP Periodic Registrations\n",
    "manager.conf": "[general]\nenabled = yes\n\n[admin]\nsecret = make4An1ce-secret\n",
    "simpleusb.conf": "[general]\n\n[node-main](!)\nrxmixerset = 500\n\n[1999](node-main)\n",
    "savenode.conf": "NODE=1999\nPASSWORD=12345\nENABLE=0\n",
}


class RecordingCLI(FakeCLI):
    def __init__(self):
        super().__init__()
        self.commands = []
        self.db: dict[str, str] = {}

    async def run(self, command):
        self.commands.append(command)
        if command.startswith("module reload "):
            return f"Module '{command.split()[-1]}' reloaded successfully."
        if command.startswith("database put "):
            family, key, value = command[len("database put "):].split(" ", 2)
            self.db[f"/{family}/{key}"] = value.strip('"')
            return "Updated database successfully"
        if command.startswith("database show "):
            prefix = "/" + "/".join(command.split()[2:])
            rows = [f"{k:<50}: {v}" for k, v in sorted(self.db.items()) if k.startswith(prefix + "/")]
            return "\n".join(rows + [f"{len(rows)} results found."])
        if command.startswith("database del "):
            family, key = command.split()[2:4]
            self.db.pop(f"/{family}/{key}", None)
            return "Database entry removed."
        if command.startswith("database deltree "):
            prefix = "/" + "/".join(command.split()[2:]) + "/"
            for k in [k for k in self.db if k.startswith(prefix)]:
                del self.db[k]
            return "removed"
        return await super().run(command) if command in self.OUTPUT else ""


@pytest.fixture
async def api(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(security, "is_group_member", lambda user, group: True)
    etc = tmp_path / "etc"
    etc.mkdir()
    for name, content in FILES.items():
        (etc / name).write_text(content)
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/systemctl.log\n")
    systemctl.chmod(0o755)
    cli = RecordingCLI()

    async def connect():
        return FakeTransport()

    async def make(recent_auth=600):
        settings = config.Settings(config_dir=str(etc), state_dir=str(tmp_path / "state"), recent_auth=recent_auth)
        app = create_app(settings, auth_connect=connect,
                         overrides={status.CLI_KEY: cli, status.UNIT_STATE_KEY: unit("active"),
                                    control.SYSTEMCTL_KEY: str(systemctl)})
        client = await aiohttp_client(app, cookie_jar=DummyCookieJar())
        base = {"X-Forwarded-Proto": "https", "Origin": f"https://{client.server.host}:{client.server.port}"}
        r = await client.post("/api/v1/auth/login", json={"user": "dev"}, headers=base)
        step = await r.json()
        r = await client.post(f"/api/v1/auth/login/{step['id']}", json={"answer": "dev"}, headers=base)
        body = await r.json()
        headers = {**base, "Cookie": f"asl_web_ui_session={r.cookies['asl_web_ui_session'].value}",
                   "X-CSRF-Token": body["session"]["csrf"]}

        class Api:
            async def call(self, method, path, payload=None):
                resp = await client.request(method, "/api/v1/" + path, json=payload, headers=headers)
                data = await resp.json() if resp.content_type == "application/json" else await resp.text()
                return resp.status, data

            async def get(self, path):
                return await self.call("GET", path)

            async def post(self, path, payload):
                return await self.call("POST", path, payload)

            async def delete(self, path):
                return await self.call("DELETE", path)

            async def change(self, payload, **apply):
                status_, plan = await self.post("nodes/plan", payload)
                assert status_ == 200, plan
                status_, res = await self.post(f"changes/{plan['id']}/apply", apply)
                return plan, status_, res

        return Api()

    class Env:
        pass

    env = Env()
    env.etc, env.cli, env.make, env.log = etc, cli, make, tmp_path / "systemctl.log"
    return env


async def test_list_nodes_first_run(api):
    a = await api.make()
    status_, body = await a.get("nodes")
    assert status_ == 200
    assert body["first_run"] is True
    assert [n["number"] for n in body["nodes"]] == ["1999"]
    node = body["nodes"][0]
    assert node["interface"] == "SimpleUSB" and node["duplex"] == 2 and node["callsign"] is None
    assert "password" not in node and node["password_set"] is False


async def test_first_run_plan_and_apply(api):
    a = await api.make()
    plan, status_, res = await a.change({"op": "first_run", "number": "2701", "password": "secret1",
                                         "interface": "SimpleUSB", "duplex": 1, "callsign": "w1aw"})
    assert status_ == 200 and res["applied"] and res["restart"]
    names = {f["name"] for f in plan["files"]}
    assert {"rpt.conf", "rpt_http_registrations.conf", "savenode.conf", "simpleusb.conf"} <= names
    rpt = (api.etc / "rpt.conf").read_text()
    assert "[2701](node-main)" in rpt and "idrecording = |iW1AW" in rpt and "2701 = radio@127.0.0.1/2701,NONE" in rpt
    assert "register => 2701:secret1@register.allstarlink.org" in (api.etc / "rpt_http_registrations.conf").read_text()
    assert "NODE=2701\nPASSWORD=secret1\nENABLE=1\n" == (api.etc / "savenode.conf").read_text()
    _, body = await a.get("nodes")
    assert body["first_run"] is False


async def test_validation_errors_name_the_field(api):
    a = await api.make()
    status_, body = await a.post("nodes/plan", {"op": "add", "number": "12345", "password": "x"})
    assert status_ == 400 and body["field"] == "number" and "cannot start" in body["message"]
    status_, body = await a.post("nodes/plan", {"op": "callsign", "node": "1999", "callsign": "x"})
    assert status_ == 400 and body["field"] == "callsign"


async def test_unchanged_plan(api):
    a = await api.make()
    status_, body = await a.post("nodes/plan", {"op": "duplex", "node": "1999", "duplex": 2})
    assert status_ == 200 and body["unchanged"] is True


async def test_remove_needs_recent_password(api):
    a = await api.make(recent_auth=0)
    await (await api.make()).change({"op": "add", "number": "1001"})
    plan, status_, res = await a.change({"op": "remove", "node": "1001"})
    assert plan["reauth"] is True
    assert status_ == 403 and res["error"] == "reauth_required"
    assert "[1001]" in (api.etc / "rpt.conf").read_text()


async def test_remove(api):
    a = await api.make()
    await a.change({"op": "add", "number": "1001"})
    plan, status_, res = await a.change({"op": "remove", "node": "1001"})
    assert status_ == 200
    assert "1001" not in (api.etc / "rpt.conf").read_text()


async def test_rename_moves_access_list(api):
    a = await api.make()
    status_, body = await a.post("nodes/1999/access", {"list": "allow", "entry": "2000", "reason": "friend"})
    assert status_ == 200 and body["mode"] == "allow" and body["allow"] == [{"entry": "2000", "reason": "friend"}]
    plan, status_, res = await a.change({"op": "rename", "node": "1999", "number": "1005"})
    assert status_ == 200 and res["warnings"] == []
    _, moved = await a.get("nodes/1005/access")
    assert moved["allow"] == [{"entry": "2000", "reason": "friend"}]
    assert "/allowlist/1999/2000" not in api.cli.db


async def test_access_list_validation_and_removal(api):
    a = await api.make()
    status_, body = await a.post("nodes/1999/access", {"list": "deny", "entry": "1999", "reason": ""})
    assert status_ == 400 and "itself" in body["message"]
    status_, body = await a.post("nodes/1999/access", {"list": "deny", "entry": "w1aw", "reason": 'say "hi"'})
    assert status_ == 400 and body["field"] == "reason"
    await a.post("nodes/1999/access", {"list": "deny", "entry": "w1aw", "reason": "noisy"})
    status_, body = await a.delete("nodes/1999/access/deny/W1AW")
    assert status_ == 200 and body["mode"] == "open"
    status_, _ = await a.get("nodes/4242/access")
    assert status_ == 404


async def test_unwritable_file_is_reported(api):
    a = await api.make()
    os.chmod(api.etc / "iax.conf", stat.S_IRUSR)
    try:
        status_, body = await a.post("nodes/plan", {"op": "iax_port", "port": 4570})
    finally:
        os.chmod(api.etc / "iax.conf", 0o644)
    if os.geteuid() == 0:
        pytest.skip("root can write anything")
    assert status_ == 409 and body["error"] == "not_writable" and body["files"][0].endswith("iax.conf")


async def test_ami_secret_changes_admin_only(api):
    a = await api.make()
    plan, status_, _ = await a.change({"op": "ami_secret", "secret": "NewSecret-12345"})
    assert status_ == 200
    assert "secret = NewSecret-12345" in (api.etc / "manager.conf").read_text()
    assert any("allmon3.ini" in m for m in plan["allmon3"])


async def test_restart_checks_rpt_conf(api):
    a = await api.make()
    status_, _ = await a.post("asterisk/restart", {})
    assert status_ == 200 and api.log.read_text() == "--no-ask-password restart asterisk.service\n"
    (api.etc / "rpt.conf").write_text(FILES["rpt.conf"] + '#include "missing.conf"\n')
    status_, body = await a.post("asterisk/restart", {})
    assert status_ == 409 and body["error"] == "rpt_errors" and body["first_error"]
    status_, _ = await a.post("asterisk/restart", {"confirm_errors": True})
    assert status_ == 200


async def test_stop_and_reboot_need_recent_password(api):
    a = await api.make(recent_auth=0)
    for path in ("asterisk/stop", "system/reboot"):
        status_, body = await a.post(path, {})
        assert status_ == 403 and body["error"] == "reauth_required"
    assert not api.log.exists()


async def test_interface_switch_carries_ptt_polarity(api):
    (api.etc / "simpleusb.conf").write_text("[general]\n\n[node-main](!)\ninvertptt = yes\ncarrierfrom = usbinvert\n\n"
                                            "[1999](node-main)\ndevstr =\n")
    (api.etc / "usbradio.conf").write_text("[general]\n\n[node-main](!)\ninvertptt = no\ncarrierfrom = dsp\n\n")
    a = await api.make()
    plan, status_, res = await a.change({"op": "interface", "node": "1999", "interface": "USBRadio"})
    assert status_ == 200
    notes = " ".join(n["text"] for n in plan["notes"])
    assert "PTT polarity carried over" in notes and "Carrier (COS) detection changes" in notes
    from asl_web_ui.configengine.model import load
    radio = load("usbradio.conf", config_dir=str(api.etc))
    assert radio.value("1999", "invertptt") == "yes"
    assert radio.value("1999", "carrierfrom") == "dsp"  # reported, not changed


FUNCTIONS = "[functions-main](!)\n1 = ilink,1\n2 = ilink,2\n3 = ilink,3\n"


def _with_functions(api, extra=""):
    rpt = FILES["rpt.conf"].replace("[functions-main](!)\n", FUNCTIONS + extra)
    (api.etc / "rpt.conf").write_text(rpt)


async def test_connect_at_startup(api):
    _with_functions(api)
    a = await api.make()
    _, node = await a.get("nodes/1999")
    assert node["startup"]["macro"] is None and node["startup"]["permanent_available"] is False
    plan, status_, _ = await a.change({"op": "startup_link", "node": "1999", "target": "2000", "mode": "transceive"})
    assert status_ == 200 and "+startup_macro = *32000" in plan["files"][0]["diff"]
    _, node = await a.get("nodes/1999")
    assert node["startup"] | {"macro": None} == {"macro": None, "funcchar": "*", "target": "2000",
                                                 "mode": "transceive", "permanent": False, "custom": False,
                                                 "permanent_available": False}
    status_, body = await a.post("nodes/plan", {"op": "startup_link", "node": "1999", "target": "2000",
                                                "permanent": True})
    assert status_ == 409 and body["field"] == "permanent"
    plan, status_, _ = await a.change({"op": "startup_link", "node": "1999", "target": None})
    assert status_ == 200 and "-startup_macro = *32000" in plan["files"][0]["diff"]


async def test_connect_at_startup_permanent_and_custom(api):
    _with_functions(api, "812 = ilink,12\n813 = ilink,13 ; permanent\n")
    (api.etc / "rpt.conf").write_text((api.etc / "rpt.conf").read_text().replace(
        "rxchannel = SimpleUSB/1999      ; SimpleUSB\n", "rxchannel = SimpleUSB/1999      ; SimpleUSB\nstartup_macro = *81348496\n"))
    a = await api.make()
    _, node = await a.get("nodes/1999")
    assert (node["startup"]["target"], node["startup"]["mode"], node["startup"]["permanent"]) == ("48496", "transceive", True)
    (api.etc / "rpt.conf").write_text((api.etc / "rpt.conf").read_text().replace("*81348496", "*8132000*70"))
    _, node = await a.get("nodes/1999")
    assert node["startup"]["custom"] is True
    status_, body = await a.post("nodes/plan", {"op": "startup_link", "node": "1999", "target": "2001"})
    assert status_ == 409 and body["error"] == "custom_macro"
    plan, status_, _ = await a.change({"op": "startup_link", "node": "1999", "target": "2001", "mode": "monitor",
                                       "permanent": True, "replace_custom": True})
    assert status_ == 200 and "+startup_macro = *8122001" in plan["files"][0]["diff"]


async def test_custom_startup_macro_survives_other_changes(api):
    # A startup_macro that is not a link command (*698 announces the node's
    # address) is reported as custom and kept through other edits (#65).
    _with_functions(api)
    (api.etc / "rpt.conf").write_text((api.etc / "rpt.conf").read_text().replace(
        "rxchannel = SimpleUSB/1999      ; SimpleUSB\n", "rxchannel = SimpleUSB/1999      ; SimpleUSB\nstartup_macro = *698\n"))
    a = await api.make()
    _, node = await a.get("nodes/1999")
    assert node["startup"]["custom"] is True and node["startup"]["target"] is None
    status_, body = await a.post("nodes/plan", {"op": "startup_link", "node": "1999", "target": None})
    assert status_ == 409 and body["error"] == "custom_macro"
    _, status_, _ = await a.change({"op": "rename", "node": "1999", "number": "2001"})
    assert status_ == 200
    _, node = await a.get("nodes/2001")
    assert node["startup"]["macro"] == "*698" and node["startup"]["custom"] is True


async def test_add_permanent_link_commands(api):
    _with_functions(api)
    a = await api.make()
    plan, status_, _ = await a.change({"op": "permanent_links", "node": "1999"})
    assert status_ == 200
    diff = plan["files"][0]["diff"]
    assert all(f"+{c} = ilink,{c[1:]}" in diff for c in ("811", "812", "813"))
    assert "[functions](functions-main)" in diff  # added to the node's stanza, not the template
    _, node = await a.get("nodes/1999")
    assert node["startup"]["permanent_available"] is True
    plan, status_, _ = await a.change({"op": "startup_link", "node": "1999", "target": "2000", "permanent": True})
    assert "+startup_macro = *8132000" in plan["files"][0]["diff"]


async def test_permanent_link_commands_refuse_clashes(api):
    _with_functions(api, "81 = status,12\n")
    a = await api.make()
    status_, body = await a.post("nodes/plan", {"op": "permanent_links", "node": "1999"})
    assert status_ == 409 and "clash with code 81" in body["message"]


async def test_several_operations_as_one_change(api):
    _with_functions(api)
    a = await api.make()
    # The rename is listed first but runs last, so the others still find node 1999.
    plan, status_, res = await a.change({"ops": [
        {"op": "rename", "node": "1999", "number": "2000"},
        {"op": "callsign", "node": "1999", "callsign": "N0CALL"},
        {"op": "permanent_links", "node": "1999"},
        {"op": "startup_link", "node": "1999", "target": "2001", "permanent": True},
    ]})
    assert status_ == 200 and res["applied"]
    assert plan["action"] == ("node 1999: call sign, add permanent link commands, connect at startup; "
                              "change node number 1999 to 2000")
    _, node = await a.get("nodes/2000")
    assert node["callsign"] == "N0CALL" and node["startup"]["target"] == "2001" and node["startup"]["permanent"]
    status_, body = await a.post("nodes/plan", {"ops": [{"op": "callsign", "node": "2000", "callsign": "N0CALL"},
                                                        {"op": "duplex", "node": "2000", "duplex": 9}]})
    assert status_ == 400 and body["op"] == "duplex" and body["field"] == "duplex"
    status_, _ = await a.post("nodes/plan", {"ops": []})
    assert status_ == 400


async def test_switch_registration_to_iax_and_back(api):
    a = await api.make()
    await a.change({"op": "first_run", "number": "2701", "password": "secret1"})
    _, node = await a.get("nodes/2701")
    assert node["registration"] == "http"
    plan, status_, res = await a.change({"op": "registration", "method": "iax"})
    assert status_ == 200 and res["restart"]
    assert any(n["severity"] == "warning" for n in plan["notes"])
    modules = (api.etc / "modules.conf").read_text()
    assert "noload  = res_rpt_http_registrations.so  ; RPT HTTP Periodic Registrations" in modules
    iax = (api.etc / "iax.conf").read_text()
    assert "\nregister => 2701:secret1@register.allstarlink.org" in iax
    # The HTTP line stays, for switching back.
    assert "register => 2701:secret1@" in (api.etc / "rpt_http_registrations.conf").read_text()
    _, node = await a.get("nodes/2701")
    assert node["registration"] == "iax" and node["password_set"]

    # A node added while IAX registration is in use registers with IAX too.
    await a.change({"op": "add", "number": "2702", "password": "secret2"})
    assert "\nregister => 2702:secret2@register.allstarlink.org" in (api.etc / "iax.conf").read_text()
    # Changing the password changes it in both places.
    await a.change({"op": "password", "node": "2701", "password": "secret3"})
    assert "\nregister => 2701:secret3@" in (api.etc / "iax.conf").read_text()
    assert "register => 2701:secret3@" in (api.etc / "rpt_http_registrations.conf").read_text()

    _, status_, _ = await a.change({"op": "registration", "method": "http"})
    assert status_ == 200
    assert "require = res_rpt_http_registrations.so" in (api.etc / "modules.conf").read_text()
    iax = (api.etc / "iax.conf").read_text()
    assert ";register => 2701:secret3@" in iax and ";register => 2702:secret2@" in iax
    assert "\nregister =>" not in iax
    _, node = await a.get("nodes/2702")
    assert node["registration"] == "http"
    status_, body = await a.post("nodes/plan", {"op": "registration", "method": "http"})
    assert status_ == 200 and body["unchanged"] is True


async def test_switch_registration_needs_a_password(api):
    a = await api.make()
    status_, body = await a.post("nodes/plan", {"op": "registration", "method": "iax"})
    assert status_ == 409 and body["error"] == "requirement"
    status_, body = await a.post("nodes/plan", {"op": "registration", "method": "sip"})
    assert status_ == 400 and body["field"] == "method"


async def test_telemetry(api):
    a = await api.make()
    _, node = await a.get("nodes/1999")
    assert node["telemetry"]["telemetry"]["section"] == "telemetry"
    assert node["telemetry"]["node"]["idrecording"]["value"] == "|iNOTSET"
    plan, status_, res = await a.change({"op": "telemetry", "node": "1999", "settings": {"idrecording": "|mW1AW"},
                                         "tones": {"ct2": "|t(660,880,150,2048)"}, "morse": {"speed": "25"}})
    assert status_ == 200 and res["restart"]
    assert plan["action"] == "node 1999: ID and telemetry"
    _, node = await a.get("nodes/1999")
    tones = {t["name"]: t for t in node["telemetry"]["telemetry"]["tones"]}
    assert node["telemetry"]["telemetry"]["section"] == "telemetry-1999" and tones["ct2"]["own"]
    assert node["telemetry"]["morse"]["settings"]["speed"]["value"] == "25"
    status_, body = await a.post("nodes/plan", {"op": "telemetry", "node": "1999", "settings": {"idtime": "10"}})
    assert status_ == 400 and body["field"] == "idtime"


async def test_new_node_uses_dual_stack_servers_with_app_rpt_3_11(api, monkeypatch):
    from asl_web_ui import servers
    monkeypatch.setattr(servers, "installed_app_rpt", lambda: (3, 11, 0))
    (api.etc / "rpt_http_registrations.conf").write_text("[general]\n\n[registrations]\n")
    (api.etc / "iax.conf").write_text("[general]\nbindport = 4569\n")
    a = await api.make()
    _, status_, res = await a.change({"op": "first_run", "number": "2701", "password": "secret1",
                                      "interface": "SimpleUSB", "duplex": 1, "callsign": "w1aw"})
    assert status_ == 200 and res["applied"]
    assert "register => 2701:secret1@provision.allstarlink.org" in (api.etc / "rpt_http_registrations.conf").read_text()
    assert ";register => 2701:secret1@provision.allstarlink.org" in (api.etc / "iax.conf").read_text()
    assert "statpost_url = https://beacon.allstarlink.org" in (api.etc / "rpt.conf").read_text()


async def test_new_node_uses_legacy_servers_before_app_rpt_3_11(api):
    (api.etc / "rpt_http_registrations.conf").write_text("[general]\n\n[registrations]\n")
    a = await api.make()
    await a.change({"op": "first_run", "number": "2701", "password": "secret1", "interface": "SimpleUSB", "duplex": 1})
    assert "register => 2701:secret1@register.allstarlink.org" in (api.etc / "rpt_http_registrations.conf").read_text()
    assert "statpost_url = http://stats.allstarlink.org/uhandler" in (api.etc / "rpt.conf").read_text()


async def test_iax_port_goes_before_dual_stack_bindaddr(api):
    # chan_iax2 binds each bindaddr with the bindport read so far.
    (api.etc / "iax.conf").write_text("[general]\nbindaddr = 0.0.0.0\nbindaddr = ::\nregister_dual_stack = yes\n"
                                      "disallow = all\n")
    a = await api.make()
    _, status_, res = await a.change({"op": "iax_port", "port": 4570})
    assert status_ == 200 and res["applied"]
    assert (api.etc / "iax.conf").read_text().startswith("[general]\nbindport = 4570\nbindaddr = 0.0.0.0\n")


async def test_iax_port_after_bindaddr_is_flagged(api):
    (api.etc / "iax.conf").write_text("[general]\nbindaddr = ::\nbindport = 4569\n")
    a = await api.make()
    plan, status_, _ = await a.change({"op": "iax_port", "port": 4570})
    assert status_ == 200
    assert any("bindport comes after bindaddr" in n["text"] for n in plan["notes"])


DUAL_STACK_IAX = ("[general]\nbindport = 4569\n\nbindaddr = 0.0.0.0              ; Allow IPv4 connections\n\n"
                  "bindaddr = ::                   ; Allow IPv4 *and* IPv6 connections\n\n"
                  "register_dual_stack = yes\n\ndisallow = all\n")


@pytest.fixture
def app_rpt_3_11(monkeypatch):
    from asl_web_ui import servers
    monkeypatch.setattr(servers, "installed_app_rpt", lambda: (3, 11, 0))


async def test_ipv6_off_and_on_again(api, app_rpt_3_11):
    (api.etc / "iax.conf").write_text(DUAL_STACK_IAX)
    a = await api.make()
    plan, status_, res = await a.change({"op": "ipv6", "enabled": False})
    assert status_ == 200 and res["applied"] and res["restart"]
    iax = (api.etc / "iax.conf").read_text()
    assert "\nbindaddr = 0.0.0.0" in iax and "\n;bindaddr = ::" in iax
    assert any("IPv4 only" in n["text"] for n in plan["notes"])

    _, status_, res = await a.change({"op": "ipv6", "enabled": True})
    assert status_ == 200 and res["applied"]
    assert (api.etc / "iax.conf").read_text() == DUAL_STACK_IAX
    assert "register_dual_stack = yes" in (api.etc / "rpt_http_registrations.conf").read_text()

    status_, body = await a.post("nodes/plan", {"op": "ipv6", "enabled": True})
    assert status_ == 200 and body.get("unchanged"), body


async def test_ipv6_on_for_a_config_without_bindaddr(api, app_rpt_3_11):
    # iax.conf from before 3.11: no bindaddr, so chan_iax2 binds 0.0.0.0 alone.
    (api.etc / "iax.conf").write_text("[general]\nbindport = 4569\ndisallow = all\n")
    a = await api.make()
    _, status_, _ = await a.change({"op": "ipv6", "enabled": True})
    assert status_ == 200
    iax = (api.etc / "iax.conf").read_text()
    assert iax.startswith("[general]\nbindport = 4569\nbindaddr = 0.0.0.0\nbindaddr = ::\n"), iax
    assert "register_dual_stack = yes" in iax


async def test_ipv6_needs_app_rpt_3_11(api):
    (api.etc / "iax.conf").write_text("[general]\nbindport = 4569\n")
    a = await api.make()
    status_, body = await a.post("nodes/plan", {"op": "ipv6", "enabled": True})
    assert status_ in (400, 409) and "3.11" in body["message"], body
    # Turning it off is always possible.
    (api.etc / "iax.conf").write_text(DUAL_STACK_IAX)
    _, status_, _ = await a.change({"op": "ipv6", "enabled": False})
    assert status_ == 200


async def test_ipv6_choice(api, monkeypatch):
    from asl_web_ui import ipv6, servers

    async def working():
        return {"working": True, "address": "2001:db8::5", "error": None}
    monkeypatch.setattr(ipv6, "native_ipv6", working)
    (api.etc / "iax.conf").write_text("[general]\nbindport = 4569\n")
    a = await api.make()
    status_, body = await a.call("GET", "asterisk/ipv6")
    assert status_ == 200, body
    # app_rpt 3.10: no IPv6 to offer, whatever the network has.
    assert body == {"supported": False, "enabled": False, "recommended": False,
                    "native": {"working": True, "address": "2001:db8::5", "error": None}}

    monkeypatch.setattr(servers, "installed_app_rpt", lambda: (3, 11, 0))
    (api.etc / "iax.conf").write_text(DUAL_STACK_IAX)
    _, body = await a.call("GET", "asterisk/ipv6")
    assert body["supported"] and body["enabled"] and body["recommended"]
