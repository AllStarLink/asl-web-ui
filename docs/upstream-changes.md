# Upstream changes needed by asl-web-ui

asl-web-ui needs changes in two other AllStarLink packages. This file records
them in enough detail to implement later. asl-web-ui is designed on the
assumption that they will be accepted. Until they ship, asl-web-ui uses the
fallbacks described under each change.

Status: change 1 is implemented and awaiting review and an asl3 beta
package (2026-10-18). Changes 2 and 3 have not been started.

---

## 1. ASL3: `asl-node-auth-check --json`

Repository: `AllStarLink/ASL3`, file `bin/asl-node-auth-check` (and its man page
`bin/asl-node-auth-check.1.md`).

**Status:** implemented on branch `anac-json` of `AllStarLink/ASL3` (commit
`977927b`, 2026-10-18) together with the fix for ASL3 issue #207, which
stopped indented `bindport` lines in iax.conf from being found. Not yet
released in an asl3 package. What follows is the implemented design;
where the implementation adds to or settles something the request left open,
this section says so.

### Why

The web UI's Diagnostics page shows the node connectivity check as grouped,
color-coded results with fix-it hints. Parsing the current text output
(`     Error: ...` lines under `Testing node N:` headings) breaks whenever wording
changes, and it gives no stable way to attach a hint to a specific check.

### Change

Add a `--json` option. Without it, the text output stays exactly as it is now.

With `--json`, the script prints one JSON document on stdout and nothing else
(no banner, no text lines):

```json
{
  "schema": 1,
  "tool_version": "3.x.y",
  "started": "2026-10-13T18:20:41Z",
  "finished": "2026-10-13T18:21:09Z",
  "result": "error",
  "counts": { "error": 2, "warning": 0, "ok": 11, "info": 2 },
  "sections": [
    {
      "id": "config",
      "node": null,
      "complete": true,
      "findings": [
        { "id": "config.nodes", "level": "info",
          "message": "rpt.conf has configuration for: 63001",
          "data": { "nodes": ["63001"] } }
      ]
    },
    { "id": "public_ip", "node": null, "complete": true, "findings": [] },
    { "id": "node", "node": "63001", "complete": true, "findings": [] }
  ]
}
```

- `level` is one of `ok`, `info`, `warning`, `error`. These are the same four levels the text mode prints.
- `message` is the same human-readable text the text mode prints.
- `id` is a stable identifier. asl-web-ui keys its fix-it hints on it, so
  existing ids must never change meaning; add new ids instead.
- `data` holds the machine-readable values behind the message, such as addresses,
  ports, timestamps (ISO 8601 UTC) and round-trip times. Field names are listed below.
- `complete` is `false` when a section stopped early, for example after a
  registration failure.
- `result` is the worst level found, or `"aborted"` if the run could not
  continue. `info` ranks below `ok`, so a run with only `ok` and `info`
  findings reports `"ok"`.
- `data` is always present; it is `{}` when a finding has no values.
- Sections are `run` (only when the run stops before the configuration
  checks), `config`, `public_ip` and one `node` section per checked node.

### Finding ids

| id | Current text (abridged) | `data` fields |
|---|---|---|
| `config.nodes` | rpt.conf has configuration for: … | `nodes` |
| `config.no_nodes` | NO NODE ARE CONFIGURED IN rpt.conf | — |
| `config.private_node_skipped` | Skipping evaluation of private node N | `node` |
| `config.include_missing` | Include target not found | `target`, `from` |
| `config.file_unreadable` | Config file not found / Permission denied reading / Error reading | `file`, `reason` |
| `config.registration_lines` | FILE contains N registration line(s) | `file`, `count` |
| `config.registration_invalid` | Invalid registration >> … << in FILE | `file`, `value` |
| `config.no_registrations` | NO VALID REGISTRATIONS EXIST … | — |
| `config.registrations` | Registrations present for configured node(s): … | `nodes` |
| `config.duplicate_registrations` | Duplicated HTTP and IAX registrations for: … | `nodes` |
| `config.missing_registration` | No registration present for configured node(s): … | `nodes` |
| `config.missing_configuration` | No configuration present for registrations for node(s): … | `nodes` |
| `config.node_not_found` | Node N is not configured on this system (`--node` only) | `node` |
| `public_ip.http_probe` | IP from URL reports: … / IP test to URL failed. IPv4 probes go to conntest-east1/west1/west2, IPv6 probes to conntest-east1-v6/west2-v6; IPv6 probes are listed only if at least one IPv6 probe answered | `url`, `ip` (null on failure), `family` (4 or 6) |
| `public_ip.iax_probe` | IP from HOST reports: … / IP test to HOST failed. Same hosts and IPv6 rule as `http_probe` | `host`, `ip` (null on failure), `family` (4 or 6) |
| `public_ip.http_consensus` | HTTP IP probes have / DO NOT have consensus (IPv4 probes only) | `ips` |
| `public_ip.iax_consensus` | IAX IP probes have / DO NOT have consensus (IPv4 probes only) | `ips` |
| `public_ip.http_iax_match` | HTTP and IAX probes perceive the same IP / different IPs, likely CGNAT (warning) / not compared, not both IPv4 (info). Only when both have consensus; ASL3 #198 | `http_ip`, `iax_ip` |
| `public_ip.ipv6_consensus` | IPv6 HTTP and IAX probes perceive the same IP (ok) / different IPs, temporary (privacy) addresses can cause this (warning) / no IPv6 connectivity to the test servers, IPv6 not tested (info) | `ips` |
| `node.well_formed` | Node registration config is well-formed / range or host errors | `node`, `reghost` |
| `node.registration_type` | Node registration type is HTTP/IAX | `type` |
| `node.regserver_reachable` | HOST is (un)reachable (via HTTP); HOST is the node's reghost (register.allstarlink.org or provision.allstarlink.org), or register.allstarlink.org if the reghost is malformed | `host` |
| `node.registration_state` | HTTP/IAX registration state [over IPv4/IPv6] is … / no apparent attempt. With app_rpt 3.11 `register_dual_stack = yes` there is one per address family; a failed IPv6 registration beside a working IPv4 one is a warning when this server has no IPv6, otherwise an error | `type`, `state`, `family` (4, 6 or null) |
| `node.perceived_address` | Perceived HTTP/IAX IP:PORT [over IPv4/IPv6] for this node is … (one per successful registration) | `address`, `family` |
| `node.registrar` | Registered [over IPv4/IPv6] to NAME - IP, or … to IP (no reverse DNS name) (one per successful registration) | `name` (null without a PTR record), `ip`, `family` |
| `node.bindport_missing` | bindport does not appear to be set in iax.conf (info; 4569 is assumed) | `file` |
| `node.udp_port` | Server-set UDP port matches / does not match bindport | `registered_port`, `bindport` |
| `node.stats_unavailable` | No stats available / stats missing fields | `reason` |
| `node.registered_recently` | Node registration within 10 minutes / not registered in last 10 minutes | `registered_at` |
| `node.ip_last_changed` | Last time IP changed was … | `changed_at` |
| `node.dns_registration` | AllStarLink DNS publishes node N at TARGET port P (ok) / no SRV record, addresses not checked (warning) / DNS lookup failed (warning) | `target`, `port` |
| `node.dns_ipv4` | Published A record(s) vs this server's public IPv4 (IAX probe consensus, else HTTP): match (ok) / mismatch, proxy or change not registered yet (warning) / A published but public IPv4 unknown (warning) / no A while this server has IPv4 (warning) / neither (info) / lookup failed (warning). Only when `node.dns_registration` is ok | `published` (list; null if the lookup failed), `public_ip` |
| `node.dns_ipv6` | Same for AAAA and the public IPv6 (`public_ip.ipv6_consensus`), except: no AAAA is info (registered over IPv4 only); a mismatch may also be a temporary (privacy) address | `published`, `public_ip` |
| `node.inbound_reachability` | IPv4: incoming connections to IAX … successful / failed / no IPv4 address / test service not responding or rate-limited / not tested | `status`, `address`, `port`, `rtt_ms`, `reason`, `retry_after` |
| `node.inbound_reachability_ipv6` | IPv6: incoming connections to IAX … successful / failed / no IPv6 address / not tested. Only when nodeprobe completed a check of a registered node | `status`, `address`, `port`, `rtt_ms`, `reason`, `retry_after` |
| `node.checks_stopped` | Stopping node checks due to registration failure | — |
| `run.permission_denied` | Access denied: script must run as root or asterisk | `user` |
| `run.internal_error` | Unexpected error (`--json` only; the run is aborted) | `type` |

Fixed values:

- `config.file_unreadable` `reason`: `not_found`, `permission_denied`, `error`.
- `node.stats_unavailable` `reason`: `no_stats`, `no_node`, `no_server`,
  `no_udpport`, `no_registration_info`, `no_regseconds`. `no_stats` prints
  as an error but counts as a warning in the text mode's per-node total.
- `node.inbound_reachability` `status`: `ok`, `unreachable`, `no_address`,
  `not_tested`, `nodeping_unavailable`, `not_registered`, `unknown`.
  `node.inbound_reachability_ipv6` `status`: `ok`, `unreachable`,
  `no_address`, `not_tested`, `unknown`. Both come from
  nodeprobe.allstarlink.org (`nodeping_unavailable` keeps its name for
  compatibility). Levels: `unreachable` is an error on either family;
  `no_address` is info when the other family has an address, otherwise a
  warning; `not_tested` (a problem on the service's side), `unknown`,
  `nodeping_unavailable` and `not_registered` are warnings. `rtt_ms` is
  null unless `status` is `ok`. `reason` is the probe failure for
  `unreachable` (`timeout`, `refused`, `no_route`, `bad_reply`) and
  `not_tested` (`prober_no_route`, `internal`), the service problem for
  `nodeping_unavailable` (`rate_limited`, `dns_unavailable`, `bad_node`,
  `no_response`), otherwise null. `retry_after` (seconds) is set only for
  `nodeping_unavailable`.
- `node.registration_state` `state` is null when there was no registration
  attempt.

### Behavior changes (both modes)

1. **Exit status.** The fatal stops currently call bare `sys.exit()`, which exits
   0. Use:
   - `0`: no errors;
   - `1`: one or more errors;
   - `2`: aborted (the run could not continue);
   - `3`: not running as root or asterisk.

   Warnings alone exit 0.
2. **"No nodes configured" never fires.** `get_rpt_nodes()` returns `[]`, never
   `None`, so the `configed_nodes is None` check in `main()` cannot trigger.
   Test for an empty list.
3. **Fatal configuration problems in JSON mode.** In JSON mode,
   duplicate/missing registrations and "no registrations" must still produce a
   complete JSON document (`result: "aborted"`, the finding included, remaining
   sections omitted). They must not exit with partial output.
4. **Wrong label.** `check_http_registration()` prints "Perceived IAX IP:PORT" for an HTTP
   registration. Label it by registration type.
5. **Permission failure in JSON mode.** `require_root_or_asterisk()` must emit a JSON document
   (`result: "aborted"`, finding id `run.permission_denied`) when `--json` is
   given.

### Also add

- `--node N`: check only node N. The configuration section still runs. asl-web-ui uses this
  to re-check a single node.
- Update the man page with `--json`, `--node`, the exit codes and the schema
  version.

### Fallback until released

asl-web-ui parses the text output into the same structure, keyed by message
patterns, with the same ids and, where the text carries them, the same `data`
fields (`reason` and `status` included). It detects support with `asl-node-auth-check --help`, looking for
`--json`.

---

## 2. app_rpt: numeric "once" variants for the tuning displays

Repository: `AllStarLink/app_rpt`. Files: `channels/chan_simpleusb.c`,
`channels/chan_usbradio.c`, and possibly a shared helper in `res/res_usbradio.c`.

### Why

The web UI's native tuning page shows a live RX level meter and live
COS/CTCSS/PTT status. Today these exist only as interactive CLI loops:
`susb|radio tune menu-support b` and `… v`. Those loops redraw ASCII with `\r`
until input arrives on the console connection (`ast_radio_poll_input`).
asl-web-ui can drive them by streaming `asterisk -rx` and killing it, but it then
has to scrape bar characters to recover numbers. The drivers already use this
pattern for statistics: `y` is interactive and `Y` is "once only". The change
adds the same "once" form for the meter and the status display, with numeric
output.

### Change (both drivers, same letters and formats)

**`tune menu-support B[ms]` — one RX level sample.**
- Enable measurement the same way `tune_rxdisplay()` does: `measure_enabled`, `discfactor = 1000`, reset `amax`/`amin`.
- Wait `ms` milliseconds (default 100, clamp 20–1000).
- Restore the measurement state and print one line:

  ```
  <rxkeyed>,<apeak>,<fullscale>
  ```

  - `rxkeyed` is 0 or 1;
  - `apeak` is the raw peak, the same value `tune_rxdisplay()` uses;
  - `fullscale` is `16384`, the value the existing display scales against. The "3 kHz" and "5 kHz" marks in the TUI sit at fixed fractions of it.
- For USBRadio, read from `o->pmrChan->spsMeasure`, as its `tune_rxdisplay()` does. If there is no measure block, print `ERROR,NO_MEASURE`.

**`tune menu-support V` — status once.** Print one line:

```
<cos_mode>,<cos_active>,<ctcss_mode>,<ctcss_active>,<rxkeyed>,<txkeyed>
```

- `cos_mode` and `ctcss_mode` are 0 when detection is off (`rxcdtype`/`rxsdtype` == 0), otherwise 1.
- `cos_active`, `ctcss_active` and `rxkeyed` are 0 or 1.
- `txkeyed` is `txkeyed || txtestkey`, matching the existing `v` display.

**Calibration result lines (USBRadio `a`, `d`, `i`).**
- Context: `tune_rxinput()`, `tune_rxctcss()` and `tune_rxvoice()` print progress text only.
- Change: end each with one final line that tools can parse:

  ```
  RESULT,<name>=<value>[,<name>=<value>...]
  ```

  For example `RESULT,rxmixerset=512,rxsquelchadj=480`, or `RESULT,FAILED,<reason>`. The progress text above it is unchanged.

### Compatibility

- **Additive only.** The existing letters, including the CSV of `menu-support 0`/`0+4`, keep their exact output, as the driver comments already promise.
- **Error output:** both new commands print the existing `USB_UNASSIGNED_FMT` line when `!o->hasusb`.

### Fallback until released

asl-web-ui streams the interactive `b` and `v` loops and parses them:
- **Meter:** count the filled bar characters, out of 75 columns, to estimate `apeak`.
- **Status:** read the `Keyed`/`Clear`/`Off` fields.
- **Calibrations:** parse the existing progress text for the final setting.

It detects support by sending `B` and checking for the numeric line.

---

## 3. app_rpt: saving tune settings rewrites every included file

Repository: `AllStarLink/app_rpt`. Files: `channels/chan_simpleusb.c` and
`channels/chan_usbradio.c`, `tune_write()`, which saves with
`ast_config_text_file_save2()`.

### Observed (asl3-asterisk 3.10.8, nodes 2102 and 2104, 2026-10-15)

Saving tune settings (`menu-support j`, used by the classic tune menus and
by asl-web-ui) rewrites not only `simpleusb.conf` / `usbradio.conf` but also
every file they include: all of `custom/simpleusb/*.conf` (or
`custom/usbradio/*.conf`), which asl3-menu ships. In each rewritten file:

- the "Automatically generated configuration file" header is added or its
  date updated;
- two more blank lines are inserted after the header, on every save, so
  the customization files grow with each save;
- the main file's own formatting changes (`devstr=` becomes `devstr = `,
  keys the file did not have, such as `rxctcssadj`, `fever` and `txslimsp`,
  are added).

### Change

Write only the tune settings, in the main file: either update the existing
`key = value` lines of the device's section in place, or save with the
flags that keep included files untouched. The blank-line growth should not
happen in any case.

### What asl-web-ui does meanwhile

The tuning page shows the diff of every file the save changed, and none of
them count as "restart needed".

---

## Version-dependent behavior asl-web-ui already accounts for

**app_rpt 3.10.5** (verified 2026-10-13 against a private Asterisk instance):
- `module reload app_rpt` with an invalid `rpt.conf` logs *"Radio Repeater
  disabled"*, takes every node down, and still prints *"Module 'app_rpt'
  reloaded successfully."*
- Newer app_rpt source aborts the reload and keeps the old state.
- asl-web-ui warns before any reload or restart while `rpt.conf` has errors, on all versions.

This is already fixed upstream. It needs no change, but asl-web-ui's messages
are version-aware because of it.
