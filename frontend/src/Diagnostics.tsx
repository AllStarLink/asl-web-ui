import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  CardFooter,
  CardTitle,
  Content,
  DescriptionList,
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
  ExpandableSection,
  FormSelect,
  FormSelectOption,
  Gallery,
  Label,
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
  PageSection,
  Spinner,
  Title,
} from "@patternfly/react-core";
import { Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import CheckCircleIcon from "@patternfly/react-icons/dist/esm/icons/check-circle-icon";
import ExclamationTriangleIcon from "@patternfly/react-icons/dist/esm/icons/exclamation-triangle-icon";
import ExternalLinkAltIcon from "@patternfly/react-icons/dist/esm/icons/external-link-alt-icon";
import InfoCircleIcon from "@patternfly/react-icons/dist/esm/icons/info-circle-icon";
import TimesCircleIcon from "@patternfly/react-icons/dist/esm/icons/times-circle-icon";

import { get, message, post, Status } from "./api";
import { size, Started } from "./backupsApi";
import { useJob } from "./Job";
import { cockpitUrl } from "./networkApi";
import { go } from "./useRoute";

export type AuthFinding = { id: string; level: "ok" | "info" | "warning" | "error"; message: string; data: Record<string, unknown> };
export type AuthSection = { id: string; node: string | null; complete: boolean; findings: AuthFinding[] };
export type Connectivity = {
  result: "ok" | "warning" | "error" | "aborted";
  counts: Record<string, number>;
  sections: AuthSection[];
  checked_at: number;
  duration: number;
  raw?: string;
  // whether the nodes used IPv6 (iax.conf) when the check ran
  ipv6_enabled?: boolean;
};
type DiagnosticsData = {
  connectivity: Connectivity | null;
  nodelist: { installed: boolean; enabled: boolean; timer_active: boolean; last_result?: string };
  packages: { name: string; version: string }[];
  // dahdi-dkms, while it is installed; blockers say why it should stay.
  dahdi: { version: string; blockers: string[] } | null;
};

// Inbound reachability (nodeprobe), per address family. --json leaves out the advice
// the text mode prints after a failure, so it is given here from the reason.
function reachabilityHint(f: AuthFinding, c: Connectivity): string | null {
  const d = f.data;
  const ipv6 = f.id === "node.inbound_reachability_ipv6";
  if (ipv6 && d.status === "unreachable" && c.ipv6_enabled === false)
    return "IPv6 is off in Asterisk › Settings, but AllStarLink DNS still publishes this node's IPv6 address from "
      + "when it was on. Other nodes that try it fall back to IPv4. AllStarLink drops it about two hours after the "
      + "last IPv6 registration; run the check again then. If you want IPv6, turn it back on.";
  const port = typeof d.port === "number" ? d.port : 4569;
  switch (d.status) {
    case "nodeping_unavailable":
      if (d.reason === "rate_limited")
        return typeof d.retry_after === "number"
          ? `The inbound test service limits how often it tests one address. Run the check again in ${d.retry_after} `
            + "seconds."
          : "The inbound test service limits how often it tests one address. Run the check again in a minute.";
      return "The inbound test service did not answer; it may be busy. Run the check again in a few minutes.";
    case "not_registered":
      return "AllStarLink does not see the node as registered yet, so the inbound test was skipped.";
    case "not_tested":
    case "unknown":
      return "The inbound test service had a problem of its own; run the check again later.";
    case "no_address":
      return "AllStarLink publishes no address for this node, so other nodes cannot find it. Check its registration "
        + "above.";
    case "unreachable":
      break;
    default:
      return null;
  }
  const where = typeof d.address === "string"
    ? ` ${d.address} is the address AllStarLink publishes for this node; if it belongs to a proxy or tunnel, check `
      + "that service too."
    : "";
  switch (d.reason) {
    case "refused":
      return `UDP port ${port} reaches a host, but nothing listens on it: check that ${ipv6 ? "the firewall lets it "
        + "through to this server" : "the router forwards it to this server"} and that Asterisk is running.${where}`;
    case "no_route":
      return `The address cannot be reached: check this server's ${ipv6 ? "IPv6 " : ""}internet connection.${where}`;
    case "bad_reply":
      return `Something other than this node's Asterisk answered on UDP port ${port}: check the ${ipv6 ? "firewall"
        : "port forwarding"} on your router.${where}`;
  }
  if (ipv6)
    return `Other nodes cannot connect over IPv6. IPv6 needs no port forwarding, but the router's IPv6 firewall must `
      + `allow incoming UDP port ${port} to this server's address, as must any firewall on the server.${where}`;
  return `Other nodes cannot connect: forward UDP port ${port} (Asterisk › Settings) on your router to this server, `
    + `and allow it in any firewall.${where}`;
}

// What to do about a problem, keyed on the check's finding id.
function hint(f: AuthFinding, c: Connectivity): string | null {
  if (f.level !== "error" && f.level !== "warning") return null;
  const d = f.data as Record<string, string>;
  switch (f.id) {
    case "config.missing_registration":
      return "Set the node's password on its General tab; that adds the registration.";
    case "config.missing_configuration":
      return "A registration line names a node that is not configured. On a new installation this is the sample line "
        + "for node 1234: set up your node and it is replaced. Otherwise remove the line in Manual Config Edit "
        + "(rpt_http_registrations.conf).";
    case "config.duplicate_registrations":
      return "Register each node one way only: keep the HTTP registration and comment out the register line in iax.conf.";
    case "config.no_registrations":
    case "config.no_nodes":
      return "Set up a public node with its AllStarLink password on the Nodes page.";
    case "public_ip.http_consensus":
    case "public_ip.iax_consensus":
      return "Different services see different addresses for this server. Your internet provider may use carrier-grade "
        + "NAT (CGNAT), which keeps other nodes from connecting. Ask the provider for a public IPv4 address.";
    case "public_ip.http_iax_match":
      return `Web traffic leaves from ${d.http_ip ?? "one address"} but AllStarLink (IAX) traffic from `
        + `${d.iax_ip ?? "another"}. This usually means your internet provider uses carrier-grade NAT (CGNAT), which `
        + "keeps other nodes from connecting in. Ask the provider for a public IPv4 address, or use a VPN or tunnel "
        + "service that gives the node one.";
    case "public_ip.ipv6_consensus":
      return "Different test services see different IPv6 addresses for this server. Temporary (privacy) IPv6 "
        + "addresses can cause this; other nodes connect to the address the node registers with.";
    case "node.registration_state":
      // app_rpt 3.11 registers over IPv4 and IPv6 separately; the password is the same for both
      if (f.data.family === 6)
        return "The IPv6 registration failed, so other nodes cannot reach this node over IPv6. Check this server's "
          + "IPv6 connection. If it has no IPv6, turn IPv6 off in Asterisk › Settings.";
      return "Check the node password on the node's General tab against the AllStarLink portal.";
    case "node.dns_registration":
      return "Other nodes find this node through AllStarLink DNS. A node that registered in the last few minutes may "
        + "not be published yet; run the check again later.";
    case "node.dns_ipv4":
    case "node.dns_ipv6":
      return "The address AllStarLink publishes for this node is not the one the test services see for this server. "
        + "That is expected behind a proxy or tunnel; otherwise the node has not re-registered since the address "
        + "changed. Run the check again in a few minutes.";
    case "node.regserver_reachable":
      return "This server cannot reach the AllStarLink registration server: check its internet connection and DNS.";
    case "node.udp_port":
      return `AllStarLink sees port ${d.registered_port ?? "?"}, but Asterisk listens on ${d.bindport ?? "?"}. That is `
        + "fine if your router forwards one to the other; the inbound connection test below tells.";
    case "node.inbound_reachability":
    case "node.inbound_reachability_ipv6":
      return reachabilityHint(f, c);
    case "run.internal_error":
      return "The check stopped with an unexpected error. Run it again; if it keeps happening, report the message "
        + "above to AllStarLink.";
    case "node.registered_recently":
      return "The node has not registered in the last 10 minutes: check the password and the internet connection.";
    case "public_ip.http_probe":
    case "public_ip.iax_probe":
      return "One test service did not answer; this is often temporary.";
    default:
      return null;
  }
}

function LevelIcon({ level }: { level: AuthFinding["level"] }) {
  if (level === "error") return <TimesCircleIcon className="asl-err" />;
  if (level === "warning") return <ExclamationTriangleIcon className="asl-warn" />;
  if (level === "ok") return <CheckCircleIcon className="asl-ok" />;
  return <InfoCircleIcon className="asl-info" />;
}

export function ResultLabel({ result }: { result: Connectivity["result"] }) {
  if (result === "ok") return <Label color="green" icon={<CheckCircleIcon />}>No problems</Label>;
  if (result === "warning") return <Label color="orange" icon={<ExclamationTriangleIcon />}>Warnings</Label>;
  if (result === "aborted") return <Label color="red" icon={<TimesCircleIcon />}>Could not complete</Label>;
  return <Label color="red" icon={<TimesCircleIcon />}>Problems found</Label>;
}

const SECTION_TITLES: Record<string, string> = { run: "Check", config: "Configuration", public_ip: "Public address" };

function ConnectivityResult({ c }: { c: Connectivity }) {
  return (
    <div className="asl-stack">
      {c.sections.filter((s) => s.findings.length > 0).map((s, i) => (
        <div key={i}>
          <Title headingLevel="h3" size="md" className="asl-subhead">
            {s.id === "node" ? `Node ${s.node}` : SECTION_TITLES[s.id] ?? s.id}
            {!s.complete && <span className="asl-sub"> · stopped early</span>}
          </Title>
          <ul className="asl-findings">
            {s.findings.filter((f) => !f.id.endsWith("_note") && f.id !== "node.summary").map((f, j) => (
              <li key={j}>
                <LevelIcon level={f.level} />
                <span>
                  {f.message}
                  {hint(f, c) && <span className="asl-sub asl-hint">{hint(f, c)}</span>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ))}
      {c.raw && (
        <ExpandableSection toggleText="Full output">
          <pre className="asl-job-log">{c.raw.trim()}</pre>
        </ExpandableSection>
      )}
    </div>
  );
}

type AsteriskLog =
  | { path: string; exists: false }
  | { path: string; exists: true; size: number; modified: number; lines: number; text: string; more: boolean };

const LINE_CHOICES = [100, 200, 500, 1000, 5000, 10000];

// Asterisk's messages.log: the last lines, newest at the bottom.
function LogLine({ line }: { line: string }) {
  const cls = /\] (ERROR|WARNING)\[/.exec(line)?.[1];
  return <span className={cls === "ERROR" ? "asl-log-error" : cls === "WARNING" ? "asl-log-warning" : undefined}>{line}{"\n"}</span>;
}

function AsteriskLogCard() {
  const [lines, setLines] = useState(200);
  const [log, setLog] = useState<AsteriskLog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pre = useRef<HTMLPreElement>(null);

  const load = useCallback(async (n: number) => {
    setBusy(true);
    try {
      setLog(await get<AsteriskLog>(`diagnostics/log?lines=${n}`));
      setError(null);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    void load(lines);
  }, [load, lines]);
  useLayoutEffect(() => {
    if (pre.current) pre.current.scrollTop = pre.current.scrollHeight;
  }, [log]);

  return (
    <Card>
      <CardTitle>Asterisk log</CardTitle>
      <CardBody>
        <div className="asl-stack">
          <div className="asl-buttons">
            <span>Show the last</span>
            <FormSelect id="log-lines" aria-label="Number of lines" value={String(lines)} className="asl-log-lines"
                        onChange={(_e, v) => setLines(Number(v))}>
              {LINE_CHOICES.map((n) => (
                <FormSelectOption key={n} value={String(n)} label={`${n.toLocaleString()} lines`} />
              ))}
            </FormSelect>
            <Button variant="secondary" onClick={() => load(lines)} isLoading={busy} isDisabled={busy}>Refresh</Button>
            {log?.exists && (
              <Button variant="link" component="a" href="api/v1/diagnostics/log/download">
                Download the whole log ({size(log.size)})
              </Button>
            )}
          </div>
          {error && <Alert variant="danger" isInline title={error} />}
          {log && !log.exists && <Content component="p" className="asl-sub">{log.path} does not exist yet.</Content>}
          {log?.exists && (
            <>
              <pre ref={pre} className="asl-job-log asl-log" aria-label="Asterisk log">
                {log.text ? log.text.replace(/\n$/, "").split("\n").map((l, i) => <LogLine key={i} line={l} />)
                  : <span className="asl-sub">The log is empty.</span>}
              </pre>
              <Content component="p" className="asl-sub">
                <code>{log.path}</code>, last written {when(log.modified)}.
                {log.more ? ` Showing the last ${log.lines.toLocaleString()} lines.` : ""} Older entries are in the
                rotated files next to it (messages.log.1 …).
              </Content>
            </>
          )}
        </div>
      </CardBody>
    </Card>
  );
}

type Updates = {
  updates: { name: string; installed: string; available: string; security: boolean }[];
  lists_updated: number | null;
  cockpit: boolean; // cockpit-packagekit, Cockpit's Software Updates page
};

// Package lists older than this may not show recent updates.
const STALE_LISTS = 7 * 24 * 3600;

// Pending package updates, from the lists apt has. "Check for updates"
// refreshes the lists first; installing updates is left to Cockpit, which asks
// for an administrator's password.
function UpdatesCard({ runJob }: { runJob: ReturnType<typeof useJob>[1] }) {
  const [data, setData] = useState<Updates | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      setData(await get<Updates>("diagnostics/updates"));
      setError(null);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const refresh = async () => {
    await runJob("Refresh the package lists", () => post<Started>("diagnostics/updates/refresh", {}));
    await load();
  };

  const count = data?.updates.length ?? 0;
  const security = data?.updates.filter((u) => u.security).length ?? 0;
  const stale = data?.lists_updated != null && Date.now() / 1000 - data.lists_updated > STALE_LISTS;
  return (
    <Card>
      <CardTitle>Software updates</CardTitle>
      <CardBody>
        <div className="asl-stack">
          {error && <Alert variant="danger" isInline title={error} />}
          {!data && !error && <Spinner size="md" aria-label="Checking for updates" />}
          {data && (
            <>
              <div className="asl-buttons">
                {count === 0 ? (
                  <Label color="green" icon={<CheckCircleIcon />}>Up to date</Label>
                ) : (
                  <Label color="orange" icon={<ExclamationTriangleIcon />}>
                    {count === 1 ? "1 update available" : `${count} updates available`}
                  </Label>
                )}
                {security > 0 && (
                  <Label color="red">{security === 1 ? "1 security update" : `${security} security updates`}</Label>
                )}
                {data.lists_updated != null && (
                  <span className="asl-sub">Package lists last refreshed {when(data.lists_updated)}</span>
                )}
              </div>
              {stale && (
                <Content component="p" className="asl-sub">
                  The package lists are more than a week old, so recent updates may be missing. Check for updates
                  to refresh them.
                </Content>
              )}
              {count > 0 && (
                <ExpandableSection toggleText="Packages">
                  <Table aria-label="Pending updates" variant="compact">
                    <Thead>
                      <Tr>
                        <Th>Package</Th>
                        <Th>Installed</Th>
                        <Th>Available</Th>
                      </Tr>
                    </Thead>
                    <Tbody>
                      {data.updates.map((u) => (
                        <Tr key={u.name}>
                          <Td dataLabel="Package">
                            {u.name}{u.security && <> <Label color="red" isCompact>security</Label></>}
                          </Td>
                          <Td dataLabel="Installed"><code>{u.installed}</code></Td>
                          <Td dataLabel="Available"><code>{u.available}</code></Td>
                        </Tr>
                      ))}
                    </Tbody>
                  </Table>
                </ExpandableSection>
              )}
              {count > 0 && (data.cockpit ? (
                <Content component="p">
                  Install updates in Cockpit, which opens in a new tab. Log in there with an account that can
                  administer this server.
                </Content>
              ) : (
                <Content component="p">
                  Cockpit's Software Updates page (package cockpit-packagekit) is not installed. Install the updates
                  from a shell with <code>sudo apt update && sudo apt upgrade</code>.
                </Content>
              ))}
            </>
          )}
        </div>
      </CardBody>
      <CardFooter>
        <div className="asl-buttons">
          {data?.cockpit && count > 0 && (
            <Button component="a" variant="primary" href={cockpitUrl("updates")} target="_blank"
                    rel="noopener noreferrer" icon={<ExternalLinkAltIcon />} iconPosition="end">
              Apply updates in Cockpit
            </Button>
          )}
          <Button variant="secondary" onClick={refresh} isLoading={busy} isDisabled={busy}>Check for updates</Button>
        </div>
      </CardFooter>
    </Card>
  );
}

export function when(epoch: number): string {
  return new Date(epoch * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function Diagnostics({ status }: { status: Status | null }) {
  const [data, setData] = useState<DiagnosticsData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [regserver, setRegserver] = useState<{ available: boolean; message: string } | null>(null);
  const [checking, setChecking] = useState(false);
  const [nodelistMsg, setNodelistMsg] = useState<string | null>(null);
  const [confirmDahdi, setConfirmDahdi] = useState(false);
  const [jobElement, runJob] = useJob();

  const load = useCallback(async () => {
    try {
      setData(await get<DiagnosticsData>("diagnostics"));
    } catch (err) {
      setError(message(err));
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const connectivity = async () => {
    await runJob("Node connectivity check", () => post<Started>("diagnostics/connectivity", {}));
    await load();
  };
  const checkRegserver = async () => {
    setChecking(true);
    try {
      setRegserver(await post("diagnostics/registration-server", {}));
    } catch (err) {
      setRegserver({ available: false, message: message(err) });
    } finally {
      setChecking(false);
    }
  };
  const restartNodelist = async () => {
    setNodelistMsg(null);
    try {
      await post("diagnostics/nodelist/restart", {});
      setNodelistMsg("Restarted.");
      await load();
    } catch (err) {
      setNodelistMsg(message(err));
    }
  };

  const removeDahdi = async () => {
    setConfirmDahdi(false);
    await runJob("Uninstall the DAHDI kernel modules", () => post<Started>("diagnostics/dahdi/remove", {}));
    await load();
  };

  const c = data?.connectivity;
  return (
    <>
      {jobElement}
      <PageSection className="asl-page-head">
        <Title headingLevel="h1">Diagnostics</Title>
        <Content component="p">Check that your nodes can register and be reached.</Content>
      </PageSection>
      <PageSection>
        {error && <Alert variant="danger" isInline title={error} />}
        {!data && !error && <Spinner aria-label="Loading" />}
        {data && (
          <div className="asl-stack">
            <Card>
              <CardTitle>Node connectivity check</CardTitle>
              <CardBody>
                <div className="asl-stack">
                  <Content component="p">
                    Checks the registration settings, the address the internet sees for this server, each public
                    node's registration and whether other nodes can connect in. It takes about 30 seconds.
                  </Content>
                  {c ? (
                    <>
                      <div className="asl-buttons">
                        <ResultLabel result={c.result} />
                        <span className="asl-sub">Last checked {when(c.checked_at)}</span>
                      </div>
                      <ConnectivityResult c={c} />
                    </>
                  ) : (
                    <Content component="p" className="asl-sub">Not checked yet.</Content>
                  )}
                </div>
              </CardBody>
              <CardFooter>
                <Button onClick={connectivity}>{c ? "Check again" : "Run the check"}</Button>
              </CardFooter>
            </Card>
            <Gallery hasGutter minWidths={{ default: "100%", lg: "28rem" }}>
              <Card>
                <CardTitle>Basic checks</CardTitle>
                <CardBody>
                  <DescriptionList isCompact>
                    <DescriptionListGroup>
                      <DescriptionListTerm>Internet</DescriptionListTerm>
                      <DescriptionListDescription>
                        <Button variant="link" isInline onClick={() =>
                          runJob("Ping 8.8.8.8 (Google DNS)", () => post<Started>("diagnostics/ping", {}))}>
                          Ping 8.8.8.8
                        </Button>
                      </DescriptionListDescription>
                    </DescriptionListGroup>
                    <DescriptionListGroup>
                      <DescriptionListTerm>AllStarLink registration server</DescriptionListTerm>
                      <DescriptionListDescription>
                        <div className="asl-buttons">
                          <Button variant="link" isInline onClick={checkRegserver} isLoading={checking}>Check</Button>
                          {regserver && (
                            <Label color={regserver.available ? "green" : "red"}>{regserver.message}</Label>
                          )}
                        </div>
                      </DescriptionListDescription>
                    </DescriptionListGroup>
                    {data.nodelist.installed && (
                      <DescriptionListGroup>
                        <DescriptionListTerm>Node list service</DescriptionListTerm>
                        <DescriptionListDescription>
                          {!data.nodelist.enabled ? (
                            <div className="asl-buttons">
                              <Label color="green">Not enabled</Label>
                              <span className="asl-sub">Not needed unless a legacy application requires it.</span>
                            </div>
                          ) : (
                            <div className="asl-buttons">
                              {data.nodelist.timer_active ? (
                                <Label color="green">Running</Label>
                              ) : (
                                <Label color="orange">Not running</Label>
                              )}
                              <Button variant="link" isInline onClick={restartNodelist}>Restart</Button>
                              {nodelistMsg && <span className="asl-sub">{nodelistMsg}</span>}
                            </div>
                          )}
                        </DescriptionListDescription>
                      </DescriptionListGroup>
                    )}
                    {data.dahdi && (
                      <DescriptionListGroup>
                        <DescriptionListTerm>DAHDI kernel modules</DescriptionListTerm>
                        <DescriptionListDescription>
                          {data.dahdi.blockers.length === 0 ? (
                            <div className="asl-buttons">
                              <Label color="orange" icon={<ExclamationTriangleIcon />}>Still installed</Label>
                              <Button variant="link" isInline onClick={() => setConfirmDahdi(true)}>Uninstall…</Button>
                              <span className="asl-sub">
                                AllStarLink no longer needs them, and they are rebuilt, often unsuccessfully, on every
                                kernel update.
                              </span>
                            </div>
                          ) : (
                            <div className="asl-buttons">
                              <Label color="grey">Installed</Label>
                              <span className="asl-sub">Still needed: {data.dahdi.blockers.join(" ")}</span>
                            </div>
                          )}
                        </DescriptionListDescription>
                      </DescriptionListGroup>
                    )}
                    <DescriptionListGroup>
                      <DescriptionListTerm>Asterisk</DescriptionListTerm>
                      <DescriptionListDescription>
                        {status?.versions.asterisk ?? "—"}{" "}
                        <Button variant="link" isInline onClick={() => go("asterisk")}>Status and registrations</Button>
                      </DescriptionListDescription>
                    </DescriptionListGroup>
                  </DescriptionList>
                </CardBody>
              </Card>
              <Card>
                <CardTitle>Installed AllStarLink packages</CardTitle>
                <CardBody>
                  <Table aria-label="Packages" variant="compact">
                    <Thead>
                      <Tr>
                        <Th>Package</Th>
                        <Th>Version</Th>
                      </Tr>
                    </Thead>
                    <Tbody>
                      {data.packages.map((p) => (
                        <Tr key={p.name}>
                          <Td dataLabel="Package">{p.name}</Td>
                          <Td dataLabel="Version"><code>{p.version}</code></Td>
                        </Tr>
                      ))}
                    </Tbody>
                  </Table>
                </CardBody>
              </Card>
            </Gallery>
            <UpdatesCard runJob={runJob} />
            <AsteriskLogCard />
          </div>
        )}
      </PageSection>
      <Modal isOpen={confirmDahdi} onClose={() => setConfirmDahdi(false)} variant="small" aria-labelledby="dahdi-title">
        <ModalHeader title="Uninstall the DAHDI kernel modules?" labelId="dahdi-title" />
        <ModalBody>
          This removes the dahdi-dkms package, and nothing else: if apt would remove other packages with it, it is
          left installed. Telephony boards for autopatch need it; USB and other radio interfaces do not. The modules
          already loaded stay loaded until the next restart. You can install it again with{" "}
          <code>apt install dahdi-dkms</code>.
        </ModalBody>
        <ModalFooter>
          <Button variant="primary" onClick={removeDahdi}>Uninstall</Button>
          <Button variant="link" onClick={() => setConfirmDahdi(false)}>Cancel</Button>
        </ModalFooter>
      </Modal>
    </>
  );
}
