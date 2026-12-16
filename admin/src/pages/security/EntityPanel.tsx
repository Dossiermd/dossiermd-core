import { type ReactNode, useState } from "react";
import { Link } from "react-router-dom";
import { DataTable } from "@/components/DataTable";
import { Badge, Button } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { refusalMessage, SEVERITY_LABEL, SEVERITY_TONE, type SuggestedKind } from "@/lib/secopsLabels";
import type {
  BlockDuration,
  BlockLevel,
  SecopsAccountPanelOut,
  SecopsBlockOut,
  SecopsEntityOut,
  SecopsNetworkPanelOut,
  Severity,
} from "@/lib/secopsTypes";
import { BlockDialog, LEVEL_LABEL } from "./BlockDialog";
import { Stamp } from "./OverviewTab";
import { RevokeTokenDialog } from "./RevokeTokenDialog";
import { plural, REISSUED_PHRASE_NOTE, SecureAccountDialog } from "./SecureAccountDialog";

/**
 * An action a caller asks this panel to open, with what the caller shows about it (who suggests
 * it and why). It is approved only once the matching dialog's action went through.
 */
export interface SuggestedAction {
  kind: SuggestedKind;
  /** Block only: where the duration starts. */
  duration?: BlockDuration;
  /** Marks the suggestion approved: called only after the dialog's own action went through. */
  approve: () => Promise<unknown>;
  /** The suggestion's section: its accessible name, and what it shows above the panel's own controls. */
  label: string;
  notice: ReactNode;
  /** Shown when this panel doesn't name the suggestion's target. */
  mismatch: string;
  /** Said after "The action went through, but" when `approve` is refused. */
  notApproved: string;
  /** Added to the drawer's note when the suggestion can't be taken there. */
  unavailable?: string;
  /** Called once the decision was posted, or refused, so the caller can read the list again. */
  onDecided?: () => void;
}

export interface EntityPanelProps {
  entity: SecopsEntityOut;
  alertId?: string;
  suggested?: SuggestedAction;
  onChanged: () => void;
}

type Response = (
  | { kind: "secure"; userId: string }
  | { kind: "revoke"; tokenId: string }
  | { kind: "block"; level: BlockLevel; networkKey: string }
) & {
  /** Opened from the suggestion, so its success approves it. */
  viaProposal?: boolean;
};

/** The dialog a suggestion means, on what this panel shows. Null when the panel doesn't name that target. */
function suggestedResponse(entity: SecopsEntityOut, suggested: SuggestedAction): Response | null {
  const { account, network, token_id: tokenId } = entity;
  if (suggested.kind === "secure" && account) return { kind: "secure", userId: account.user_id, viaProposal: true };
  if (suggested.kind === "revoke" && tokenId) return { kind: "revoke", tokenId, viaProposal: true };
  if (suggested.kind === "block" && network) {
    return { kind: "block", level: network.level, networkKey: network.network_key, viaProposal: true };
  }
  return null;
}

const CREDENTIAL_LABEL: Record<string, string> = {
  password_change: "Password changed",
  email_change: "Email changed",
  passkey_create: "Passkey added",
  passkey_delete: "Passkey removed",
  twofa_enable: "Two-factor turned on",
  twofa_disable: "Two-factor turned off",
  twofa_recovery_reissue: "Two-factor recovery codes reissued",
  api_token_create: "API token created",
  api_token_revoke: "API token revoked",
  key_rewrap_recovery: "Recovery phrase reissued",
  secops_account_secured: "Account secured by an operator",
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <Badge tone={SEVERITY_TONE[severity]}>{SEVERITY_LABEL[severity]}</Badge>;
}

const optionalTime = (iso: string | null) => (iso ? <Stamp iso={iso} /> : "Never");
const hasPassed = (iso: string) => new Date(iso) <= new Date();

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="font-semibold">{title}</h3>
      {children}
    </section>
  );
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function AccountPanel({
  entity,
  account,
  alertId,
  respond,
}: {
  entity: SecopsEntityOut;
  account: SecopsAccountPanelOut;
  alertId?: string;
  respond: (response: Response) => void;
}) {
  const [revealed, setRevealed] = useState<{ userId: string; email: string | null } | null>(null);
  const [revealing, setRevealing] = useState(false);
  const [revealError, setRevealError] = useState<string | null>(null);
  const shown = revealed?.userId === account.user_id ? revealed : null;

  async function reveal(alert: string) {
    setRevealing(true);
    setRevealError(null);
    try {
      const fresh = await secopsApi.entity(entity.entity_type, entity.entity_key, alert, true);
      setRevealed({ userId: account.user_id, email: fresh.account?.email ?? null });
    } catch (e) {
      setRevealError(refusalMessage(e));
    } finally {
      setRevealing(false);
    }
  }

  const email = shown ? (
    (shown.email ?? "Unavailable")
  ) : alertId ? (
    <Button variant="outline" disabled={revealing} onClick={() => reveal(alertId)}>Reveal email</Button>
  ) : (
    "Hidden"
  );

  return (
    <>
      <Section title="Account">
        <Facts
          rows={[
            ["Status", account.is_active ? "Active" : "Inactive"],
            ["Two-factor", account.totp_enabled ? "On" : "Off"],
            ["Email", email],
          ]}
        />
        {revealError && <p role="alert" className="text-sm text-destructive">{revealError}</p>}
        <div className="flex flex-wrap items-center gap-3 pt-1">
          <Button variant="destructive" onClick={() => respond({ kind: "secure", userId: account.user_id })}>
            Secure this account
          </Button>
          <Link className="text-sm underline" to="/users">Deactivate account</Link>
        </div>
      </Section>

      <Section title="Passkeys">
        <DataTable
          caption="Passkeys on this account"
          empty="No passkeys."
          rows={account.passkeys}
          rowKey={(row) => row.id}
          columns={[
            { key: "created", header: "Added", render: (row) => <Stamp iso={row.created_at} /> },
            { key: "used", header: "Last used", render: (row) => optionalTime(row.last_used_at) },
          ]}
        />
      </Section>

      <Section title="API tokens">
        <DataTable
          caption="API tokens on this account"
          empty="No API tokens."
          rows={account.tokens}
          rowKey={(row) => row.id}
          columns={[
            {
              key: "token",
              header: "Token",
              render: (row) => (
                <span className="flex flex-wrap items-center gap-2">
                  <span className="font-mono">…{row.last_four}</span>
                  {row.id === entity.token_id && <Badge tone="warning">Named by this alert</Badge>}
                </span>
              ),
            },
            {
              key: "access",
              header: "Access",
              render: (row) => `${row.read_only ? "Read only" : "Read and write"}, ${plural(row.scope_count, "scope")}`,
            },
            { key: "created", header: "Created", render: (row) => <Stamp iso={row.created_at} /> },
            { key: "used", header: "Last used", render: (row) => optionalTime(row.last_used_at) },
            {
              key: "action",
              header: "Status",
              render: (row) => {
                if (row.revoked_at) return <span>Revoked <Stamp iso={row.revoked_at} /></span>;
                if (row.expires_at && hasPassed(row.expires_at)) {
                  return <span>Expired <Stamp iso={row.expires_at} /></span>;
                }
                return (
                  <Button
                    variant="outline"
                    aria-label={`Revoke token ending ${row.last_four}`}
                    onClick={() => respond({ kind: "revoke", tokenId: row.id })}
                  >
                    Revoke
                  </Button>
                );
              },
            },
          ]}
        />
      </Section>

      <Section title="Devices">
        <DataTable
          caption="Devices on this account"
          empty="No devices."
          rows={account.devices}
          rowKey={(row) => row.id}
          columns={[
            { key: "platform", header: "Platform", render: (row) => row.platform ?? "Unknown" },
            { key: "first", header: "First seen", render: (row) => <Stamp iso={row.first_seen_at} /> },
            { key: "last", header: "Last seen", render: (row) => <Stamp iso={row.last_seen_at} /> },
            {
              key: "status",
              header: "Status",
              render: (row) => (row.revoked_at ? "Signed out" : "Signed in"),
            },
          ]}
        />
      </Section>

      <Section title="Sign-ins">
        <DataTable
          caption="Recent sign-ins by network"
          empty="No sign-ins seen."
          rows={account.signins}
          rowKey={(row) => JSON.stringify(row)}
          columns={[
            { key: "at", header: "When", render: (row) => <Stamp iso={row.at} /> },
            {
              key: "network",
              header: "Network",
              render: (row) => (
                <span className="flex flex-wrap items-center gap-2">
                  <span className="font-mono">{row.network_label ?? "Unknown"}</span>
                  {row.first_seen && <Badge tone="warning">First seen</Badge>}
                  {row.new_device && <Badge tone="warning">New device</Badge>}
                </span>
              ),
            },
            {
              key: "action",
              header: "Response",
              render: ({ network_key: networkKey, network_label: label }) =>
                networkKey && (
                  <Button
                    variant="outline"
                    aria-label={`Block ${label}`}
                    onClick={() => respond({ kind: "block", level: "network", networkKey })}
                  >
                    Block
                  </Button>
                ),
            },
          ]}
        />
      </Section>

      <Section title="Credential changes in 30 days">
        <DataTable
          caption="Credential changes in the last 30 days"
          empty="No credential changes."
          rows={account.credential_changes}
          rowKey={(row) => JSON.stringify(row)}
          columns={[
            { key: "at", header: "When", render: (row) => <Stamp iso={row.at} /> },
            { key: "action", header: "Change", render: (row) => CREDENTIAL_LABEL[row.action] ?? row.action },
          ]}
        />
        {account.credential_changes.some((row) => row.action === "key_rewrap_recovery") && (
          <p className="rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm">
            {REISSUED_PHRASE_NOTE}
          </p>
        )}
      </Section>
    </>
  );
}

function blockStatus(block: SecopsBlockOut): string {
  if (block.lifted_at) return "Lifted";
  if (hasPassed(block.expires_at)) return "Expired";
  return block.enforced ? "Active" : "Not enforced";
}

function NetworkPanel({
  network,
  respond,
}: {
  network: SecopsNetworkPanelOut;
  respond: (response: Response) => void;
}) {
  return (
    <>
      <Section title="Network">
        <Facts
          rows={[
            ["Network", <span key="label" className="font-mono">{network.label}</span>],
            ["Covers", LEVEL_LABEL[network.level]],
            ["Accounts seen on sign-in or refresh", network.accounts_seen_lower_bound ?? "Unknown"],
            ["Successful sign-ins", network.successes],
            ["Failed attempts", network.failures],
            [
              "Failure ratio",
              network.failure_ratio === null ? "No attempts seen" : `${Math.round(network.failure_ratio * 100)}%`,
            ],
            ["First seen", network.first_seen_at ? <Stamp key="first" iso={network.first_seen_at} /> : "Unknown"],
          ]}
        />
        <p className="text-sm text-muted-foreground">This count is a lower bound.</p>
        <Button
          variant="destructive"
          onClick={() => respond({ kind: "block", level: network.level, networkKey: network.network_key })}
        >
          Block this network
        </Button>
      </Section>
      <Section title="Block history">
        <DataTable
          caption="Blocks on this network"
          empty="Never blocked."
          rows={network.blocks}
          rowKey={(row) => row.id}
          columns={[
            { key: "created", header: "Created", render: (row) => <Stamp iso={row.created_at} /> },
            { key: "expires", header: "Expires", render: (row) => <Stamp iso={row.expires_at} /> },
            { key: "status", header: "Status", render: blockStatus },
          ]}
        />
      </Section>
    </>
  );
}

export function EntityPanel({ entity, alertId, suggested, onChanged }: EntityPanelProps) {
  const proposed = suggested ? suggestedResponse(entity, suggested) : null;
  // The suggestion's own dialog opens at once; the panel's buttons open the same dialogs on their own.
  const [response, setResponse] = useState<Response | null>(proposed);
  const [approved, setApproved] = useState(false);
  // The action ran for this suggestion, so it is never offered again from here: a second run would act twice.
  const [acted, setActed] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const close = () => setResponse(null);
  const respond = (next: Response) => setResponse({ ...next, viaProposal: false });
  const { account, network } = entity;
  // The suggestion the open dialog belongs to, if it was opened for one.
  const proposal = response?.viaProposal ? suggested : undefined;

  async function done() {
    onChanged();
    if (!proposal) return;
    setActed(true);
    // The action stands whatever this answers, so a refusal is shown and never retried.
    try {
      await proposal.approve();
      setApproved(true);
      setDecisionError(null);
    } catch (e) {
      setDecisionError(
        `The action went through, but ${proposal.notApproved} ${refusalMessage(e)}`,
      );
    }
    proposal.onDecided?.();
  }

  return (
    <div className="space-y-6">
      {suggested && (
        <section aria-label={suggested.label} className="space-y-2 rounded-md border border-border bg-muted p-3 text-sm">
          {suggested.notice}
          {approved ? (
            <p>Approved.</p>
          ) : acted ? null : proposed ? (
            <Button variant="outline" onClick={() => setResponse(proposed)}>Review suggested action</Button>
          ) : (
            <p>{suggested.mismatch}</p>
          )}
          {decisionError && <p role="alert" className="text-destructive">{decisionError}</p>}
        </section>
      )}
      {account && <AccountPanel entity={entity} account={account} alertId={alertId} respond={respond} />}
      {network && <NetworkPanel network={network} respond={respond} />}
      {!account && !network && (
        <p className="text-sm text-muted-foreground">
          {entity.entity_type === "subject"
            ? "No account matches that address."
            : "Nothing more is known about this entity."}
        </p>
      )}

      <Section title="Open alerts">
        <DataTable
          caption="Open alerts naming this entity"
          empty="No open alerts."
          rows={entity.open_alerts}
          rowKey={(row) => row.id}
          columns={[
            { key: "title", header: "Alert", render: (row) => row.title },
            { key: "severity", header: "Severity", render: (row) => <SeverityBadge severity={row.severity} /> },
            { key: "last", header: "Last seen", render: (row) => <Stamp iso={row.last_seen_at} /> },
          ]}
        />
      </Section>

      {/* An alert is evidence only for what it names: the server refuses it on anything else. */}
      {response?.kind === "secure" && (
        <SecureAccountDialog
          open
          userId={response.userId}
          alertId={entity.entity_type === "account" ? alertId : undefined}
          onClose={close}
          onDone={done}
        />
      )}
      {response?.kind === "revoke" && (
        <RevokeTokenDialog
          open
          tokenId={response.tokenId}
          alertId={entity.entity_type === "account" || response.tokenId === entity.token_id ? alertId : undefined}
          onClose={close}
          onDone={done}
        />
      )}
      {response?.kind === "block" && (
        <BlockDialog
          open
          level={response.level}
          networkKey={response.networkKey}
          alertId={alertId}
          defaultDuration={proposal?.duration}
          onClose={close}
          onDone={done}
        />
      )}
    </div>
  );
}
