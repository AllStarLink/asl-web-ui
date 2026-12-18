import { useEffect, useState } from "react";
import {
  Alert,
  Card,
  CardBody,
  CardFooter,
  CardTitle,
  Content,
  DescriptionList,
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
  Gallery,
  Label,
  List,
  ListItem,
  PageSection,
  Spinner,
  Title,
  Button,
  Modal,
  ModalBody,
  ModalFooter,
  ModalHeader,
} from "@patternfly/react-core";
import CheckCircleIcon from "@patternfly/react-icons/dist/esm/icons/check-circle-icon";
import ExclamationTriangleIcon from "@patternfly/react-icons/dist/esm/icons/exclamation-triangle-icon";
import InfoCircleIcon from "@patternfly/react-icons/dist/esm/icons/info-circle-icon";
import LockIcon from "@patternfly/react-icons/dist/esm/icons/lock-icon";
import TimesCircleIcon from "@patternfly/react-icons/dist/esm/icons/times-circle-icon";

import { get, message, PiFlags, Status, SystemInfo, SystemStats } from "./api";
import { Connectivity, ResultLabel, when } from "./Diagnostics";
import { byteSize, duration } from "./format";
import { FirstRun, useNodeList, useNodeWizard } from "./Nodes";
import { systemAction } from "./nodesApi";
import { useReauth } from "./Reauth";
import { go } from "./useRoute";

// Reboot and Shut down, as in Cockpit's overview. Both confirm and ask for
// the password again.
function PowerButtons({ hostname }: { hostname: string }) {
  const [reauthElement, withReauth] = useReauth();
  const [ask, setAsk] = useState<"reboot" | "poweroff" | null>(null);
  const [state, setState] = useState<{ error?: string; done?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const go_ = async () => {
    if (!ask) return;
    setBusy(true);
    try {
      const res = await withReauth(() => systemAction(ask));
      if (res) setState({ done: ask === "reboot" ? "The system is restarting. This page reconnects when it is back."
        : "The system is shutting down." });
    } catch (err) {
      setState({ error: message(err) });
    } finally {
      setBusy(false);
      setAsk(null);
    }
  };
  const word = ask === "reboot" ? "Restart" : "Shut down";
  return (
    <div className="asl-buttons">
      {reauthElement}
      <Button variant="secondary" onClick={() => setAsk("reboot")}>Restart system</Button>
      <Button variant="secondary" isDanger onClick={() => setAsk("poweroff")}>Shut down</Button>
      <Modal isOpen={ask !== null} onClose={() => setAsk(null)} variant="small" aria-labelledby="power-title">
        <ModalHeader title={`${word} ${hostname}?`} labelId="power-title" titleIconVariant="warning" />
        <ModalBody>
          {ask === "reboot" ? "Your nodes go off the air until the system is back, usually within a few minutes."
            : "Your nodes go off the air. Someone must turn the computer on again by hand."}
        </ModalBody>
        <ModalFooter>
          <Button variant="danger" onClick={go_} isLoading={busy} isDisabled={busy}>{word}</Button>
          <Button variant="link" onClick={() => setAsk(null)}>Cancel</Button>
        </ModalFooter>
      </Modal>
      {state && (
        <Alert variant={state.error ? "danger" : "info"} isInline isPlain title={state.error ?? state.done ?? ""} />
      )}
    </div>
  );
}

export function AsteriskState({ status }: { status: Status | null }) {
  if (!status) return <Spinner size="sm" aria-label="Loading" />;
  const a = status.asterisk;
  if (a.state !== "active") return <Label color="red" icon={<TimesCircleIcon />}>Stopped</Label>;
  if (!a.reachable) return <Label color="orange" icon={<ExclamationTriangleIcon />}>Not responding</Label>;
  return <Label color="green" icon={<CheckCircleIcon />}>Running</Label>;
}

// Warning thresholds for the System Stats card. A Pi 4 or 5 starts throttling
// at 80 °C (the 3B+ at 60 °C), so 75 °C warns before that; the Pi's own
// throttle flags report actual throttling on any model.
const WARN = { percent: 90, temperature: 75, loadPerCore: 2 };

const PI_FLAG_TEXT: [keyof PiFlags, string][] = [
  ["throttled", "throttled"],
  ["freq_capped", "frequency capped"],
  ["soft_temp_limit", "soft temperature limit"],
];

type StatRow = { term: string; value: string; warn?: boolean; sub?: string };

function percent(part: number, whole: number): number {
  return whole > 0 ? Math.round((100 * part) / whole) : 0;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function statRows(s: SystemStats): StatRow[] {
  const rows: StatRow[] = [];
  if (s.pi_model) rows.push({ term: "Hardware", value: s.pi_model });
  const cores = s.cpu_count ? ` (${s.cpu_count} core${s.cpu_count === 1 ? "" : "s"})` : "";
  rows.push({ term: "CPU use", value: s.cpu_percent === null ? "—" : `${Math.round(s.cpu_percent)}%${cores}` });
  if (s.load_average) {
    const busy = s.cpu_count !== null && s.load_average[0] > WARN.loadPerCore * s.cpu_count;
    rows.push({
      term: "Load average",
      value: s.load_average.map((v) => v.toFixed(2)).join(", "),
      warn: busy,
      sub: busy ? "Higher than the CPU can keep up with" : "1, 5 and 15 minutes",
    });
  }
  if (s.memory) {
    const m = s.memory;
    const pct = percent(m.used, m.total);
    rows.push({ term: "Memory", value: `${byteSize(m.used)} of ${byteSize(m.total)} (${pct}%)`, warn: pct > WARN.percent });
    if (m.swap_total > 0) rows.push({ term: "Swap", value: `${byteSize(m.swap_used)} of ${byteSize(m.swap_total)}` });
  }
  if (s.disk) {
    const d = s.disk;
    const pct = percent(d.used, d.used + d.available);
    rows.push({ term: `Disk (${d.path})`, value: `${byteSize(d.used)} of ${byteSize(d.total)} (${pct}%)`, warn: pct > WARN.percent });
  }
  if (s.temperature !== null) {
    rows.push({ term: "CPU temperature", value: `${s.temperature.toFixed(0)} °C`, warn: s.temperature >= WARN.temperature });
  }
  if (s.pi_model) {
    const t = s.pi_throttled;
    if (!t) {
      rows.push({ term: "Power", value: "—", sub: "Could not read the Pi's firmware flags" });
    } else {
      rows.push(
        t.now.under_voltage
          ? { term: "Power", value: "Under-voltage now", warn: true, sub: "Use a better power supply or cable" }
          : t.since_boot.under_voltage
            ? { term: "Power", value: "Under-voltage since boot", warn: true, sub: "Use a better power supply or cable" }
            : { term: "Power", value: "OK" },
      );
      const now = PI_FLAG_TEXT.filter(([k]) => t.now[k]).map(([, text]) => text);
      const before = PI_FLAG_TEXT.filter(([k]) => t.since_boot[k]).map(([, text]) => text);
      rows.push(
        now.length
          ? { term: "Throttling", value: `${capitalize(now.join(", "))} now`, warn: true }
          : before.length
            ? { term: "Throttling", value: `${capitalize(before.join(", "))} since boot`, warn: true }
            : { term: "Throttling", value: "None" },
      );
    }
  }
  return rows;
}

function SystemStatsList({ status }: { status: Status | null }) {
  if (!status) return <Spinner size="md" aria-label="Loading" />;
  return (
    <DescriptionList isHorizontal isCompact>
      {statRows(status.system).map((r) => (
        <DescriptionListGroup key={r.term}>
          <DescriptionListTerm>{r.term}</DescriptionListTerm>
          <DescriptionListDescription>
            {r.warn && <ExclamationTriangleIcon className="asl-warn" />} {r.value}
            {r.sub && <div className="asl-sub">{r.sub}</div>}
          </DescriptionListDescription>
        </DescriptionListGroup>
      ))}
    </DescriptionList>
  );
}

// With dual-stack registration (app_rpt 3.11) a node registers over IPv4 and IPv6 separately; it is
// registered when either is. The family that is not shows beside it.
function failedFamilies(node: Status["nodes"][number]) {
  const families = node.families ?? [];
  return families.length > 1 ? families.filter((f) => f.state !== "Registered") : [];
}

export function RegistrationLabel({ node }: { node: Status["nodes"][number] }) {
  if (node.private) return <Label icon={<LockIcon />}>Private · not registered</Label>;
  if (node.registration === "Registered") {
    const families = node.families ?? [];
    const failed = failedFamilies(node);
    if (families.length < 2) return <Label color="green" icon={<CheckCircleIcon />}>Registered</Label>;
    if (failed.length === 0)
      return <Label color="green" icon={<CheckCircleIcon />}>Registered · IPv4 and IPv6</Label>;
    const ok = families.find((f) => f.state === "Registered");
    return (
      <span className="asl-buttons">
        <Label color="green" icon={<CheckCircleIcon />}>Registered · IPv{ok?.family}</Label>
        {failed.map((f) => (
          <Label key={f.family} color="orange" icon={<ExclamationTriangleIcon />}>IPv{f.family}: {f.state}</Label>
        ))}
      </span>
    );
  }
  return (
    <Label color="orange" icon={<ExclamationTriangleIcon />}>
      {node.registration ?? "No registration"}
    </Label>
  );
}

function Health({ status }: { status: Status | null }) {
  const [check, setCheck] = useState<Connectivity | null | undefined>(undefined);
  useEffect(() => {
    get<{ connectivity: Connectivity | null }>("diagnostics").then((d) => setCheck(d.connectivity), () => setCheck(null));
  }, []);
  if (!status) return <Spinner size="md" aria-label="Loading" />;
  const items: { ok: boolean; text: string; sub?: string }[] = [];
  const a = status.asterisk;
  items.push(
    a.state === "active" && a.reachable
      ? { ok: true, text: "Asterisk is running", sub: `for ${duration(a.uptime)}` }
      : { ok: false, text: a.state === "active" ? "Asterisk is not responding" : "Asterisk is not running", sub: status.error ?? undefined },
  );
  for (const n of status.nodes.filter((n) => !n.private)) {
    items.push(
      n.registration === "Registered"
        ? { ok: true, text: `Node ${n.node} is registered` }
        : { ok: false, text: `Node ${n.node} is not registered`, sub: n.registration ?? "No registration attempt" },
    );
    if (n.registration === "Registered") {
      for (const f of failedFamilies(n)) {
        items.push({
          ok: false,
          text: `Node ${n.node} is not registered over IPv${f.family}`,
          sub: f.family === 6
            ? `${f.state}. Other nodes still reach it over IPv4. If this server has no IPv6, turn IPv6 off in `
              + "Asterisk › Settings."
            : `${f.state}. Other nodes still reach it over IPv6, but IPv4-only nodes cannot.`,
        });
      }
    }
  }
  return (
    <List isPlain className="asl-health">
      {check !== undefined && (
        <ListItem icon={check ? undefined : <InfoCircleIcon className="asl-info" />}>
          <div className="asl-buttons">
            {check ? <ResultLabel result={check.result} /> : null}
            <Button variant="link" isInline onClick={() => go("diagnostics")}>
              {check ? `Connectivity check, ${when(check.checked_at)}` : "Run the connectivity check"}
            </Button>
          </div>
        </ListItem>
      )}
      {items.map((i) => (
        <ListItem key={i.text} icon={i.ok ? <CheckCircleIcon className="asl-ok" /> : <ExclamationTriangleIcon className="asl-warn" />}>
          {i.text}
          {i.sub && <div className="asl-sub">{i.sub}</div>}
        </ListItem>
      ))}
    </List>
  );
}

type Props = { status: Status | null; system: SystemInfo | null };

export function Overview({ status, system }: Props) {
  const [list, , reload] = useNodeList();
  const wizard = useNodeWizard(list, reload);
  return (
    <>
      <PageSection className="asl-page-head">
        <Title headingLevel="h1">{system?.hostname ?? "Overview"}</Title>
        <Content component="p">AllStarLink node server overview.</Content>
      </PageSection>
      {list?.first_run && (
        <PageSection>
          <Card>
            <CardBody>
              <FirstRun onStart={() => wizard.start("first_run")} />
            </CardBody>
          </Card>
          {wizard.element}
        </PageSection>
      )}
      <PageSection>
        <Gallery hasGutter minWidths={{ default: "100%", lg: "28rem" }}>
          <Card>
            <CardTitle>Health</CardTitle>
            <CardBody>
              <Health status={status} />
            </CardBody>
            <CardFooter>
              <Button variant="link" isInline onClick={() => go("asterisk")}>
                Asterisk details
              </Button>
            </CardFooter>
          </Card>
          <Card>
            <CardTitle>Nodes</CardTitle>
            <CardBody>
              {!status ? (
                <Spinner size="md" aria-label="Loading" />
              ) : status.nodes.length === 0 ? (
                <Content component="p">No nodes are running.</Content>
              ) : (
                status.nodes.map((n) => (
                  <div className="asl-node-row" key={n.node}>
                    <b>{n.node}</b>
                    <RegistrationLabel node={n} />
                  </div>
                ))
              )}
            </CardBody>
            <CardFooter>
              <Button variant="link" isInline onClick={() => go("nodes")}>
                Manage nodes
              </Button>
            </CardFooter>
          </Card>
          <Card>
            <CardTitle>System Stats</CardTitle>
            <CardBody>
              <SystemStatsList status={status} />
            </CardBody>
          </Card>
          <Card>
            <CardTitle>System</CardTitle>
            <CardBody>
              <DescriptionList isHorizontal isCompact>
                {[
                  ["Hostname", system?.hostname],
                  ["Operating system", system?.os],
                  ["AllStarLink (app_rpt)", status?.versions.app_rpt],
                  ["Asterisk", status?.versions.asterisk],
                  ["asl-web-ui", system?.asl_web_ui],
                  ["Up for", system ? duration(system.uptime) : undefined],
                ].map(([term, value]) => (
                  <DescriptionListGroup key={term}>
                    <DescriptionListTerm>{term}</DescriptionListTerm>
                    <DescriptionListDescription>{value ?? "—"}</DescriptionListDescription>
                  </DescriptionListGroup>
                ))}
              </DescriptionList>
            </CardBody>
            <CardFooter>
              <PowerButtons hostname={system?.hostname ?? "this system"} />
            </CardFooter>
          </Card>
        </Gallery>
      </PageSection>
    </>
  );
}
