import { Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import {
  EMPTY_RULES,
  EMPTY_TARGETS,
  summarizeTargeting,
  TargetsEditor,
} from "@/components/TargetsEditor";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Spinner, Switch } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { INTEGRATION_FLAG_PREFIX } from "@/lib/integrations";
import type { FeatureFlag, FeatureFlagRules } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import { useStepUp } from "@/components/OperatorStepUp";

const summarize = (f: FeatureFlag): string => summarizeTargeting(f.rules, f.default_enabled);

// --- create / edit modal -------------------------------------------------------

function FlagEditor({
  flag,
  onClose,
  onSaved,
}: {
  flag: FeatureFlag | "new";
  onClose: () => void;
  onSaved: () => void;
}) {
  const stepUp = useStepUp();
  const isNew = flag === "new";
  const [key, setKey] = useState(isNew ? "" : flag.key);
  const [description, setDescription] = useState(isNew ? "" : flag.description);
  const [defaultEnabled, setDefaultEnabled] = useState(isNew ? false : flag.default_enabled);
  const [rules, setRules] = useState<FeatureFlagRules>(isNew ? EMPTY_RULES : flag.rules);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      // Who gets the flag (default or targeting) changes access for everyone, so it needs a
      // fresh passkey confirmation; a description-only edit does not.
      if (isNew) {
        const done = await stepUp("destructive", "instance", "create this flag", (receipt) =>
          api.createFlag({ key, description, default_enabled: defaultEnabled, rules }, receipt),
        );
        if (done === undefined) return;
        toast(`Created flag “${key}”`);
      } else if (
        defaultEnabled !== flag.default_enabled ||
        JSON.stringify(rules) !== JSON.stringify(flag.rules)
      ) {
        const done = await stepUp("destructive", flag.id, "change who gets this flag", (receipt) =>
          api.updateFlag(flag.id, { description, default_enabled: defaultEnabled, rules }, receipt),
        );
        if (done === undefined) return;
        toast(`Updated flag “${flag.key}”`);
      } else {
        await api.updateFlag(flag.id, { description });
        toast(`Updated flag “${flag.key}”`);
      }
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={isNew ? "New feature flag" : `Edit “${flag.key}”`} onClose={onClose}>
      <div className="space-y-4">
        {isNew && (
          <Field label="Key" htmlFor="key" hint="Lowercase slug the apps gate on, e.g. exercise.">
            <Input
              id="key"
              value={key}
              onChange={(e) => setKey(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))}
              placeholder="exercise"
            />
          </Field>
        )}
        <Field label="Description" htmlFor="desc">
          <Input
            id="desc"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="What this feature is"
          />
        </Field>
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
          target, the flag is on only for matches (allowlist). Otherwise the default applies.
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
          <Button onClick={save} disabled={busy || (isNew && !key)}>
            {busy ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

// --- page ----------------------------------------------------------------------

export function FeatureFlagsPage() {
  const stepUp = useStepUp();
  const canWrite = useRoleAtLeast("admin");
  const { data: allFlags, loading, error, reload } = useLoad(() => api.listFlags());
  // Integration flags (`integration_*`) are managed on the dedicated Integrations page with
  // their friendly names — keep them out of the raw flags list here to avoid two homes.
  const data = allFlags?.filter((f) => !f.key.startsWith(INTEGRATION_FLAG_PREFIX));
  const [editing, setEditing] = useState<FeatureFlag | "new" | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  async function quickToggle(f: FeatureFlag) {
    setBusy(f.id);
    try {
      const done = await stepUp("destructive", f.id, "change who gets this flag", (receipt) =>
        api.updateFlag(f.id, { default_enabled: !f.default_enabled }, receipt),
      );
      if (done !== undefined) reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Update failed", "error");
    } finally {
      setBusy(null);
    }
  }

  async function remove(f: FeatureFlag) {
    if (!confirm(`Delete flag “${f.key}”? This restores the registered default; other targeting rules still apply.`)) return;
    try {
      const done = await stepUp("destructive", f.id, "delete this flag", (receipt) =>
        api.deleteFlag(f.id, receipt).then(() => true),
      );
      if (done === undefined) return;
      toast(`Deleted “${f.key}”`);
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Delete failed", "error");
    }
  }

  return (
    <>
      <p>Turning this off pauses new and existing work. Revocation and data downloads stay available.</p>
      <PageHeader
        title="Feature flags"
        subtitle="Switch features on/off across web, Android and iOS — for everyone, a subset, or by country."
        action={
          canWrite && (
            <Button onClick={() => setEditing("new")}>
              <Plus className="size-4" /> New flag
            </Button>
          )
        }
      />
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load flags" hint={error} />}
      {data && data.length === 0 && <EmptyState title="No flags yet" />}
      {data && data.length > 0 && (
        <div className="space-y-2">
          {data.map((f) => (
            <Card key={f.id} className="flex flex-wrap items-center gap-3">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <code className="rounded bg-muted px-1.5 py-0.5 text-sm font-semibold">
                    {f.key}
                  </code>
                  <Badge tone={f.default_enabled ? "success" : "muted"}>
                    {summarize(f)}
                  </Badge>
                </div>
                {f.description && (
                  <p className="mt-1 truncate text-sm text-muted-foreground">{f.description}</p>
                )}
              </div>
              <div className="flex items-center gap-1">
                <Switch
                  checked={f.default_enabled}
                  disabled={!canWrite || busy === f.id}
                  onChange={() => quickToggle(f)}
                  label={`Default for ${f.key}`}
                />
                {canWrite && (
                  <>
                    <Button
                      variant="ghost"
                      className="px-2"
                      disabled={busy === f.id}
                      onClick={() => setEditing(f)}
                      aria-label={`Edit ${f.key}`}
                    >
                      <Pencil className="size-4" />
                    </Button>
                    <Button
                      variant="ghost"
                      className="px-2 text-destructive"
                      onClick={() => remove(f)}
                      aria-label={`Delete ${f.key}`}
                    >
                      <Trash2 className="size-4" />
                    </Button>
                  </>
                )}
              </div>
            </Card>
          ))}
        </div>
      )}
      {editing && (
        <FlagEditor flag={editing} onClose={() => setEditing(null)} onSaved={reload} />
      )}
    </>
  );
}
