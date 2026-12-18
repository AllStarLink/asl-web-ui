import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  ActionGroup,
  Alert,
  Button,
  Card,
  CardBody,
  CardTitle,
  Content,
  DescriptionList,
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
  Form,
  FormGroup,
  FormHelperText,
  Gallery,
  HelperText,
  HelperTextItem,
  Label,
  Spinner,
  Switch,
} from "@patternfly/react-core";

import { PlainTextInput } from "./PlainInput";
import { message } from "./api";
import { useChange } from "./ChangeReview";
import { asteriskIpv6, asteriskSettings, AsteriskSettings as Settings, Ipv6Info } from "./nodesApi";

function SettingForm({ title, children, onSubmit, valid, help }: {
  title: string; children: React.ReactNode; onSubmit: () => Promise<unknown>; valid: boolean; help: React.ReactNode;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onSubmit();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card>
      <CardTitle>{title}</CardTitle>
      <CardBody>
        <Form onSubmit={submit}>
          <Content component="p">{help}</Content>
          {children}
          {error && <Alert variant="danger" isInline isPlain title={error} />}
          <ActionGroup>
            <Button type="submit" isDisabled={!valid || busy} isLoading={busy}>
              Review change
            </Button>
          </ActionGroup>
        </Form>
      </CardBody>
    </Card>
  );
}

// AllStarLink over IPv6 (app_rpt 3.11+), for the whole server. Stock 3.11
// configuration has it on, which on an IPv4-only network leaves a failing IPv6
// registration: the recommendation follows whether this server has IPv6.
function Ipv6Card({ iaxPort, propose }: {
  iaxPort: number; propose: (op: string, params: Record<string, unknown>) => Promise<unknown>;
}) {
  const [info, setInfo] = useState<Ipv6Info | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [choice, setChoice] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // The check connects out (a few seconds without IPv6), so it is not part of the settings load.
  const load = useCallback(async () => {
    setChecking(true);
    try {
      const i = await asteriskIpv6();
      setInfo(i);
      setChoice(i.enabled);
      setLoadError(null);
    } catch (err) {
      setLoadError(message(err));
    } finally {
      setChecking(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const review = async () => {
    setBusy(true);
    setError(null);
    try {
      if (await propose("ipv6", { enabled: choice })) await load();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  let body: React.ReactNode;
  if (loadError) body = <Alert variant="danger" isInline isPlain title={loadError} />;
  else if (!info) body = <Spinner size="md" aria-label="Checking this server's IPv6" />;
  else if (!info.supported && !info.enabled)
    body = <Content component="p">This version of app_rpt uses IPv4 only. IPv6 needs app_rpt 3.11 or later.</Content>;
  else {
    const working = info.native.working;
    body = (
      <div className="asl-stack">
        <Content component="p">
          With IPv6 on, the nodes register, call and take calls over IPv6 as well as IPv4, so that other nodes can
          reach them over either one.
        </Content>
        <DescriptionList isHorizontal isCompact>
          <DescriptionListGroup>
            <DescriptionListTerm>This server's IPv6</DescriptionListTerm>
            <DescriptionListDescription>
              {working ? <><code>{info.native.address}</code> <Label color="green">Works</Label></>
                : <span className="asl-warn">{info.native.error}</span>}{" "}
              <Button variant="link" isInline isLoading={checking} isDisabled={checking} onClick={() => void load()}>
                Check again
              </Button>
            </DescriptionListDescription>
          </DescriptionListGroup>
          <DescriptionListGroup>
            <DescriptionListTerm>AllStarLink uses</DescriptionListTerm>
            <DescriptionListDescription>{info.enabled ? "IPv4 and IPv6" : "IPv4 only"}</DescriptionListDescription>
          </DescriptionListGroup>
        </DescriptionList>
        <div>
          <Switch id="asterisk-ipv6" label="Use IPv6 for AllStarLink" isChecked={choice}
            isDisabled={!info.supported && !info.enabled} onChange={(_e, v) => setChoice(v)} />
          <HelperText>
            <HelperTextItem>
              {working ? "Recommended: on. This server has working IPv6."
                : "Recommended: off. This server has no working IPv6 of its own."}
            </HelperTextItem>
          </HelperText>
        </div>
        {choice && !working && (
          <Alert variant="warning" isInline title="This server has no working IPv6">
            The nodes' IPv6 registration fails, and the connectivity check reports it. Other nodes still reach them
            over IPv4. Turn IPv6 off unless you are about to fix the IPv6 connection.
          </Alert>
        )}
        {choice && working && (
          <Alert variant="info" isInline title="Open the IAX port for IPv6 too">
            IPv6 needs no port forwarding, but your router's IPv6 firewall must let incoming UDP port {iaxPort} through
            to this server.
          </Alert>
        )}
        {!choice && working && (
          <Alert variant="warning" isInline title="Turning IPv6 off may not be a good idea">
            Nodes that only have IPv6, such as those on mobile networks or behind carrier-grade NAT with native IPv6,
            cannot call these nodes, and these nodes cannot call them.
          </Alert>
        )}
        {!choice && info.enabled && (
          <Content component="p" className="asl-sub">
            AllStarLink keeps publishing the nodes' IPv6 address for about two hours after their last IPv6
            registration. Until then, the connectivity check reports IPv6 as unreachable.
          </Content>
        )}
        {error && <Alert variant="danger" isInline isPlain title={error} />}
        <ActionGroup>
          <Button isLoading={busy} isDisabled={busy || choice === info.enabled} onClick={() => void review()}>
            Review change
          </Button>
        </ActionGroup>
      </div>
    );
  }
  return (
    <Card>
      <CardTitle>IPv6</CardTitle>
      <CardBody>{body}</CardBody>
    </Card>
  );
}

// node-setup's main-menu settings: the AMI secret and the IAX port.
export function AsteriskSettings() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState("");
  const [port, setPort] = useState("");
  const [changeElement, propose] = useChange();

  const load = useCallback(async () => {
    try {
      const s = await asteriskSettings();
      setSettings(s);
      setPort(String(s.iax_port));
    } catch (err) {
      setError(message(err));
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  if (error) return <Alert variant="danger" isInline title={error} />;
  if (!settings) return <Spinner aria-label="Loading" />;
  const secretOk = /^[0-9a-zA-Z_-]{12,}$/.test(secret);
  const portOk = /^[0-9]+$/.test(port) && Number(port) > 0 && Number(port) < 65536 && Number(port) !== settings.iax_port;
  const others = settings.ami_users.filter((u) => u.toLowerCase() !== "admin");
  return (
    <>
      <Gallery hasGutter minWidths={{ default: "100%", xl: "32rem" }}>
        <SettingForm
          title="AMI secret"
          valid={secretOk && settings.ami_admin}
          onSubmit={async () => {
            if (await propose("ami_secret", { secret })) setSecret("");
          }}
          help={<>The password of the Asterisk Manager Interface user <code>admin</code>, which Allmon3, Supermon and
            similar tools use to watch and control the node.{others.length > 0 && ` Other AMI users (${others.join(", ")}) are not changed.`}</>}
        >
          {!settings.ami_admin && <Alert variant="warning" isInline isPlain title="manager.conf has no [admin] user." />}
          <FormGroup label="New AMI secret" fieldId="ami-secret">
            <PlainTextInput id="ami-secret" type="password" value={secret} onChange={(_e, v) => setSecret(v)} autoComplete="new-password" />
            <FormHelperText>
              <HelperText>
                <HelperTextItem variant={secret && !secretOk ? "error" : "default"}>
                  Letters, numbers, underscore and dash; at least 12 characters.
                </HelperTextItem>
              </HelperText>
            </FormHelperText>
          </FormGroup>
        </SettingForm>
        <SettingForm
          title="IAX port"
          valid={portOk}
          onSubmit={async () => {
            if (await propose("iax_port", { port: Number(port) })) await load();
          }}
          help={<>The UDP port other nodes use to connect to this server. The default is 4569. The local nodes' entries
            in rpt.conf follow the new port.</>}
        >
          <FormGroup label="UDP port" fieldId="iax-port">
            <PlainTextInput id="iax-port" value={port} onChange={(_e, v) => setPort(v.trim())} inputMode="numeric" />
          </FormGroup>
        </SettingForm>
        <Ipv6Card iaxPort={settings.iax_port} propose={propose} />
      </Gallery>
      {changeElement}
    </>
  );
}
