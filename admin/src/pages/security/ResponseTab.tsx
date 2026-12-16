import { useState } from "react";
import { DataTable, type DataTableColumn } from "@/components/DataTable";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, Spinner } from "@/components/ui";
import { secopsApi } from "@/lib/secopsApi";
import { refusalMessage } from "@/lib/secopsLabels";
import type { SecopsBlockOut, SecopsResponseEventOut } from "@/lib/secopsTypes";
import { useLoad } from "@/lib/useLoad";
import { LEVEL_LABEL } from "./BlockDialog";
import { EntityLookup } from "./EntityLookup";
import { LoadFailure, Section, Stamp } from "./OverviewTab";

const HISTORY_LABEL: Record<string, string> = {
  secops_block_create: "Network blocked",
  secops_block_lift: "Block lifted",
  secops_mute_create: "Mute created",
  secops_mute_end: "Mute ended",
  secops_account_secured: "Account secured",
  secops_after_restore: "Marked after a restore",
  api_token_revoke: "API token revoked",
};

const HISTORY_COLUMNS: DataTableColumn<SecopsResponseEventOut>[] = [
  { key: "at", header: "When", render: (row) => <Stamp iso={row.at} /> },
  { key: "action", header: "Action", render: (row) => HISTORY_LABEL[row.action] ?? row.action },
  { key: "detail", header: "Detail", render: (row) => row.reason ?? "—" },
  { key: "record", header: "Record", render: (row) => (row.resource ? <span className="font-mono">{row.resource}</span> : "—") },
];

export function ResponseTab() {
  const view = useLoad(() => secopsApi.blocks());
  const stepUp = useStepUp();
  const [lifting, setLifting] = useState<string | null>(null);
  const [liftError, setLiftError] = useState<string | null>(null);

  async function lift(block: SecopsBlockOut) {
    setLifting(block.id);
    setLiftError(null);
    try {
      const done = await stepUp("security_response", block.id, "lift this block", (receipt) =>
        secopsApi.liftBlock(block.id, receipt),
      );
      if (done === undefined) return;
      toast("Block lifted. A tab that was already refused can take up to about 75 seconds to recover.");
      view.reload();
    } catch (e) {
      setLiftError(refusalMessage(e));
      if (e instanceof Error && e.message === "block_not_found") view.reload();
    } finally {
      setLifting(null);
    }
  }

  const blockColumns: DataTableColumn<SecopsBlockOut>[] = [
    { key: "network", header: "Network", render: (block) => <span className="font-mono">{block.label}</span> },
    { key: "level", header: "Covers", render: (block) => LEVEL_LABEL[block.level] },
    { key: "created", header: "Blocked at", render: (block) => <Stamp iso={block.created_at} /> },
    { key: "expires", header: "Expires", render: (block) => <Stamp iso={block.expires_at} /> },
    {
      key: "enforced",
      header: "State",
      render: (block) => (
        <Badge tone={block.enforced ? "success" : "warning"}>{block.enforced ? "Enforced" : "Not enforced"}</Badge>
      ),
    },
    {
      key: "lift",
      header: "Response",
      render: (block) => (
        <Button
          variant="outline"
          disabled={lifting === block.id}
          aria-label={`Lift block on ${block.label}`}
          onClick={() => lift(block)}
        >
          Lift
        </Button>
      ),
    },
  ];

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="outline" onClick={view.reload}>Refresh</Button>
        <EntityLookup onChanged={view.reload} />
      </div>

      {view.error ? (
        <LoadFailure what="the active blocks" error={view.error} onRetry={view.reload} />
      ) : !view.data ? (
        <Spinner />
      ) : (
        <>
          <Section title="Active blocks">
            {liftError && <p role="alert" className="text-sm text-destructive">{liftError}</p>}
            <Card>
              <DataTable
                rows={view.data.items}
                columns={blockColumns}
                rowKey={(block) => block.id}
                caption="Active blocks"
                empty="No active blocks."
              />
              {view.data.items.some((block) => !block.enforced) && (
                <p className="mt-2 text-sm text-muted-foreground">
                  A block marked Not enforced refuses nobody. Either monitoring is off here, or its
                  signature no longer verifies, which usually follows a secret rotation.
                </p>
              )}
              <p className="mt-2 text-sm text-muted-foreground">
                On an install that can't verify client addresses, a block refuses nobody, whatever its
                state says here. Check the client identity posture.
              </p>
            </Card>
          </Section>
          <Section title="Response history">
            <Card>
              <DataTable
                rows={view.data.history}
                columns={HISTORY_COLUMNS}
                rowKey={(row) => JSON.stringify(row)}
                caption="Response history"
                empty="No responses recorded."
              />
            </Card>
          </Section>
        </>
      )}
    </div>
  );
}
