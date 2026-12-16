import { Pencil, Plug } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import {
  EMPTY_RULES,
  EMPTY_TARGETS,
  summarizeTargeting,
  TargetsEditor,
} from "@/components/TargetsEditor";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, EmptyState, Modal, Spinner, Switch } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { CATEGORY_LABEL } from "@/lib/integrations";
import type { FeatureFlagRules, IntegrationAdmin } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import { useStepUp } from "@/components/OperatorStepUp";

const PLATFORM_LABEL: Record<string, string> = { web: "Web", android: "Android", ios: "iOS" };

// --- edit targeting modal ------------------------------------------------------

function IntegrationEditor({
  integration: i,
  onClose,
  onSaved,
}: {
  integration: IntegrationAdmin;
  onClose: () => void;
  onSaved: () => void;
}) {
  const stepUp = useStepUp();
  const [defaultEnabled, setDefaultEnabled] = useState(i.default_enabled);
  const [rules, setRules] = useState<FeatureFlagRules>(i.rules ?? EMPTY_RULES);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      // Changing who gets a connector needs a fresh passkey confirmation.
      const done = await stepUp("destructive", "instance", "change who gets this integration", (receipt) =>
        api.updateIntegration(i.key, { default_enabled: defaultEnabled, rules }, receipt),
      );
      if (done === undefined) return;
      toast(`Saved “${i.label}”`);
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={`Targeting — ${i.label}`} onClose={onClose}>
      <div className="space-y-4">
        <p className="text-sm text-muted-foreground">{i.description}</p>
        <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
          <div>
            <div className="text-sm font-medium">Default (all users)</div>
            <div className="text-xs text-muted-foreground">
              The baseline when no targeting rule matches.
            </div>
          </div>
          <Switch checked={defaultEnabled} onChange={setDefaultEnabled} label="Default enabled" />
        </div>

        <p className="text-xs text-muted-foreground">
          Targeting: a <strong>deny</strong> match always wins. If <strong>allow</strong> has any
          target, the integration is offered only to those users/families/countries (allowlist).
          Otherwise the default applies.
        </p>
        <TargetsEditor
          title="Allow"
          value={rules.allow ?? EMPTY_TARGETS}
          onChange={(t) => setRules((r) => ({ ...r, allow: t }))}
        />
        <TargetsEditor
          title="Deny"
          value={rules.deny ?? EMPTY_TARGETS}
          onChange={(t) => setRules((r) => ({ ...r, deny: t }))}
        />

        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={save} disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

// --- page ----------------------------------------------------------------------

export function IntegrationsPage() {
  const stepUp = useStepUp();
  const canWrite = useRoleAtLeast("admin");
  const { data, loading, error, reload } = useLoad(() => api.listIntegrations());
  const [editing, setEditing] = useState<IntegrationAdmin | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  async function quickToggle(i: IntegrationAdmin) {
    setBusy(i.key);
    try {
      const done = await stepUp("destructive", "instance", "change who gets this integration", (receipt) =>
        api.updateIntegration(i.key, { default_enabled: !i.default_enabled }, receipt),
      );
      if (done !== undefined) reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Update failed", "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        title="Integrations"
        subtitle="Enable or disable each health integration (Withings, Dexcom, LibreView CGM, Health Connect…) — for everyone, a subset of users, or by country. Same targeting engine as feature flags."
      />
      <p className="mb-4 text-sm text-muted-foreground">Turning this off pauses new and existing work. Removing connections and downloading data stay available.</p>
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load integrations" hint={error} />}
      {data && data.length === 0 && <EmptyState title="No integrations registered" />}
      {data && data.length > 0 && (
        <div className="space-y-2">
          {data.map((i) => (
            <Card key={i.key} className="flex flex-wrap items-center gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="flex items-center gap-1.5 font-semibold">
                    <Plug className="size-4 text-muted-foreground" /> {i.label}
                  </span>
                  <Badge tone="muted">{CATEGORY_LABEL[i.category] ?? i.category}</Badge>
                  {i.beta && !i.switched_off && <Badge tone="muted">Beta</Badge>}
                  {!i.switched_off && (
                    <Badge tone={i.default_enabled ? "success" : "muted"}>
                      {summarizeTargeting(i.rules, i.default_enabled)}
                    </Badge>
                  )}
                  {i.switched_off ? (
                    <Badge tone="warning">Switched off</Badge>
                  ) : (
                    !i.available && <Badge tone="warning">Planned — no connector yet</Badge>
                  )}
                  {i.available && !i.switched_off && !i.provider && !i.platforms.includes("web") && (
                    <Badge tone="success">Available on phone</Badge>
                  )}
                  {i.available && !i.configured && (
                    <Badge tone="warning">Needs server config</Badge>
                  )}
                </div>
                <p className="mt-1 text-sm text-muted-foreground">{i.description}</p>
                {i.switched_off && (
                  <p className="mt-1 text-sm text-muted-foreground">
                    This connector is switched off in code and cannot be enabled here.
                  </p>
                )}
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {i.platforms.map((p) => (
                    <span
                      key={p}
                      className="rounded bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground"
                    >
                      {PLATFORM_LABEL[p] ?? p}
                    </span>
                  ))}
                </div>
              </div>
              <div className="flex items-center gap-1">
                <Switch
                  checked={!i.switched_off && i.default_enabled}
                  disabled={!canWrite || i.switched_off || busy === i.key}
                  onChange={() => quickToggle(i)}
                  label={`Default for ${i.label}`}
                />
                {canWrite && (
                  <Button
                    variant="ghost"
                    className="px-2"
                    disabled={i.switched_off || busy === i.key}
                    onClick={() => setEditing(i)}
                    aria-label={`Edit targeting for ${i.label}`}
                  >
                    <Pencil className="size-4" />
                  </Button>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}
      {editing && (
        <IntegrationEditor
          integration={editing}
          onClose={() => setEditing(null)}
          onSaved={reload}
        />
      )}
    </>
  );
}
