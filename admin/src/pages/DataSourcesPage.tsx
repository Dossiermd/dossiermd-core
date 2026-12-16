import { RefreshCw } from "lucide-react";
import { type ReactNode, useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, EmptyState, Input, Spinner } from "@/components/ui";
import { api, ApiError, type AITestResult } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import { useStepUp } from "@/components/OperatorStepUp";
import { eeAdmin } from "#extension/admin";

type Status = {
  source: string;
  status: string;
  total_items: number;
  running_progress?: number | null;
  last_import_at?: string | null;
  last_error?: string | null;
  imported_release?: string | null;
  latest_release?: string | null;
  latest_release_url?: string | null;
  release_checked_at?: string | null;
  release_check_error?: string | null;
  update_available?: boolean;
};

// What to do when a newer release has no one-click URL (see app/services/catalog_releases.py).
const NO_URL_HINT: Record<string, ReactNode> = {
  off: "Click Import with the box empty to load the latest export.",
  icd10: (
    <>
      Copy the code-descriptions zip URL from{" "}
      <a
        className="underline"
        href="https://www.cms.gov/medicare/coding-billing/icd-10-codes"
        target="_blank"
        rel="noreferrer"
      >
        CMS
      </a>{" "}
      into the box below and click Import.
    </>
  ),
};

/** Whether a newer catalog release is out. The daily check fills these; the server decides
 * `update_available`, so this only words it. */
function ReleaseNote({
  status,
  canWrite,
  busy,
  onImport,
}: {
  status: Status;
  canWrite: boolean;
  busy: boolean;
  onImport: (ref: string) => void;
}) {
  const checked = status.release_checked_at
    ? ` · checked ${formatDateTime(status.release_checked_at)}`
    : "";
  if (status.update_available) {
    return (
      <div className="space-y-2 rounded-md bg-amber-500/15 px-2 py-1.5 text-xs text-amber-700 dark:text-amber-300">
        <p>
          Newer release available: <strong>{status.latest_release}</strong> (this server has{" "}
          {status.imported_release}).
        </p>
        {canWrite &&
          (status.latest_release_url ? (
            <Button disabled={busy} onClick={() => onImport(status.latest_release_url!)}>
              Import {status.latest_release}
            </Button>
          ) : (
            <p>{NO_URL_HINT[status.source]}</p>
          ))}
      </div>
    );
  }
  if (status.release_check_error) {
    return (
      <p className="rounded-md bg-amber-500/15 px-2 py-1 text-xs text-amber-700 dark:text-amber-300">
        Couldn't check for a newer release: {status.release_check_error}
        {checked}
      </p>
    );
  }
  if (!status.latest_release) {
    return status.imported_release ? (
      <p className="text-xs text-muted-foreground">Release {status.imported_release}</p>
    ) : null;
  }
  return (
    <p className="text-xs text-muted-foreground">
      {status.imported_release
        ? `Up to date · release ${status.imported_release}`
        : `Latest release ${status.latest_release}. This import predates release tracking — import again to record which release you have.`}
      {checked}
    </p>
  );
}

function statusTone(s: string) {
  if (s === "ok") return "success" as const;
  if (s === "error") return "destructive" as const;
  if (s === "running") return "primary" as const;
  return "muted" as const;
}

function SourceCard({
  label,
  status,
  canWrite,
  onImport,
  onSync,
}: {
  label: string;
  status: Status;
  canWrite: boolean;
  onImport: (ref: string) => Promise<void>;
  onSync?: () => Promise<void>;
}) {
  const [ref, setRef] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-semibold">{label}</h3>
        <Badge tone={statusTone(status.status)}>
          {status.status}
          {status.status === "running" && status.running_progress
            ? ` · ${status.running_progress}`
            : ""}
        </Badge>
      </div>
      <div className="text-sm text-muted-foreground">
        {status.total_items.toLocaleString()} items in catalog
        {status.last_import_at && ` · last import ${formatDateTime(status.last_import_at)}`}
      </div>
      {status.last_error && (
        <p className="rounded-md bg-destructive/10 px-2 py-1 text-xs text-destructive">
          {status.last_error}
        </p>
      )}
      <ReleaseNote
        status={status}
        canWrite={canWrite}
        busy={busy}
        onImport={(url) => run(() => onImport(url))}
      />
      {canWrite && (
        <div className="space-y-2">
          <Input
            value={ref}
            onChange={(e) => setRef(e.target.value)}
            placeholder="Download URL (optional: ICD-10, OFF and USDA have defaults)"
          />
          <div className="flex gap-2">
            <Button disabled={busy} onClick={() => run(() => onImport(ref.trim()))}>
              Import
            </Button>
            {onSync && (
              <Button variant="outline" disabled={busy} onClick={() => run(onSync)}>
                <RefreshCw className="size-4" /> Sync delta
              </Button>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}

const FOOD_LABELS: Record<string, string> = {
  off: "Open Food Facts",
  usda: "USDA FoodData Central",
};
const CODE_LABELS: Record<string, string> = {
  icd10: "ICD-10-CM",
  snomed: "SNOMED CT",
  loinc: "LOINC",
};
const SUPPLEMENT_LABELS: Record<string, string> = {
  dsld: "NIH DSLD (Dietary Supplement Label Database)",
};

export function DataSourcesPage() {
  const canWrite = useRoleAtLeast("admin");
  const canEditAI = useRoleAtLeast("super_admin");
  const food = useLoad(() => api.foodSources());
  const code = useLoad(() => api.codeSources());
  const supplement = useLoad(() => api.supplementSources());
  const stepUp = useStepUp();

  async function importFood(source: string, ref: string) {
    try {
      // A catalog import changes what every patient picks from: a fresh passkey confirmation.
      const done = await stepUp("destructive", "instance", "import this catalog", (receipt) =>
        api.importFood(source, ref ? { ref } : {}, receipt),
      );
      if (done === undefined) return;
      toast(`Import enqueued for ${source}`);
      setTimeout(() => food.reload(), 1500);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Import failed", "error");
    }
  }
  async function syncFood(source: string) {
    try {
      await api.syncFood(source);
      toast(`Delta sync enqueued for ${source}`);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Sync failed", "error");
    }
  }
  async function importCode(source: string, ref: string) {
    try {
      // A catalog import changes what every patient picks from: a fresh passkey confirmation.
      const done = await stepUp("destructive", "instance", "import this catalog", (receipt) =>
        api.importCode(source, ref ? { ref } : {}, receipt),
      );
      if (done === undefined) return;
      toast(`Import enqueued for ${source}`);
      setTimeout(() => code.reload(), 1500);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Import failed", "error");
    }
  }
  async function importSupplement(source: string, ref: string) {
    try {
      // A catalog import changes what every patient picks from: a fresh passkey confirmation.
      const done = await stepUp("destructive", "instance", "import this catalog", (receipt) =>
        api.importSupplement(source, ref ? { ref } : {}, receipt),
      );
      if (done === undefined) return;
      toast(`Import enqueued for ${source}`);
      setTimeout(() => supplement.reload(), 1500);
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Import failed", "error");
    }
  }

  return (
    <>
      <PageHeader
        title="Data sources"
        subtitle="Bulk-import the food and medical-code catalogs. Imports run in the background; searched locally — never an external call at request time."
      />

      <h2 className="mb-2 mt-2 text-sm font-semibold text-muted-foreground">Food databases</h2>
      {food.loading && <Spinner />}
      {food.error && <EmptyState title="Couldn't load food sources" hint={food.error} />}
      {food.data && (
        <div className="grid gap-4 sm:grid-cols-2">
          {food.data.map((s) => (
            <SourceCard
              key={s.source}
              label={FOOD_LABELS[s.source] ?? s.source}
              status={s}
              canWrite={canWrite}
              onImport={(ref) => importFood(s.source, ref)}
              onSync={s.source === "off" ? () => syncFood(s.source) : undefined}
            />
          ))}
        </div>
      )}

      <h2 className="mb-2 mt-6 text-sm font-semibold text-muted-foreground">Medical codes</h2>
      {code.loading && <Spinner />}
      {code.error && <EmptyState title="Couldn't load code sources" hint={code.error} />}
      {code.data && (
        <div className="grid gap-4 sm:grid-cols-2">
          {code.data.map((s) => (
            <SourceCard
              key={s.source}
              label={CODE_LABELS[s.source] ?? s.source}
              status={s}
              canWrite={canWrite}
              onImport={(ref) => importCode(s.source, ref)}
            />
          ))}
        </div>
      )}

      <h2 className="mb-2 mt-6 text-sm font-semibold text-muted-foreground">
        Supplement database
      </h2>
      {supplement.loading && <Spinner />}
      {supplement.error && (
        <EmptyState title="Couldn't load supplement sources" hint={supplement.error} />
      )}
      {supplement.data && (
        <div className="grid gap-4 sm:grid-cols-2">
          {supplement.data.map((s) => (
            <SourceCard
              key={s.source}
              label={SUPPLEMENT_LABELS[s.source] ?? s.source}
              status={s}
              canWrite={canWrite}
              onImport={(ref) => importSupplement(s.source, ref)}
            />
          ))}
        </div>
      )}

      <h2 className="mb-2 mt-6 text-sm font-semibold text-muted-foreground">AI assistant</h2>
      <AISettingsCard canWrite={canEditAI} />

      {eeAdmin.dataSourceSections.map(({ key, title, Panel }) => (
        <div key={key}>
          <h2 className="mb-2 mt-6 text-sm font-semibold text-muted-foreground">{title}</h2>
          <Panel canWrite={canWrite} />
        </div>
      ))}
    </>
  );
}

function AISettingsCard({ canWrite }: { canWrite: boolean }) {
  const stepUp = useStepUp();
  const cfg = useLoad(() => api.aiSettings());
  const [provider, setProvider] = useState<string | null>(null);
  const [baseUrl, setBaseUrl] = useState<string | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<AITestResult | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  if (cfg.loading) return <Spinner />;
  if (cfg.error || !cfg.data)
    return <EmptyState title="Couldn't load AI settings" hint={cfg.error ?? ""} />;

  const d = cfg.data;
  const p = provider ?? d.provider;
  const bu = baseUrl ?? d.base_url;
  const m = model ?? d.model;

  async function save() {
    setBusy(true);
    setSaveError(null);
    try {
      // Where decrypted PHI goes: a fresh passkey confirmation for this one change.
      const body = { provider: p, base_url: p === "extractive" ? "" : bu, model: m };
      const done = await stepUp("destructive", "instance", "change where the assistant sends data", (receipt) =>
        api.setAiSettings(body, receipt),
      );
      if (done === undefined) return;
      toast("AI settings saved");
      setProvider(null);
      setBaseUrl(null);
      setModel(null);
      cfg.reload();
    } catch (e) {
      setSaveError(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setTesting(true);
    setTestResult(null);
    try {
      // Test the in-form values (not necessarily saved yet). It points the AI service at that
      // address, so it takes the same fresh passkey confirmation as saving it.
      const body = { provider: p, base_url: p === "extractive" ? "" : bu, model: m };
      const result = await stepUp("destructive", "instance", "test where the assistant sends data", (receipt) =>
        api.testAiSettings(body, receipt),
      );
      if (result === undefined) return;
      setTestResult(result);
    } catch (e) {
      setTestResult({ ok: false, answer: "", error: e instanceof ApiError ? e.message : "failed", latency_ms: 0 });
    } finally {
      setTesting(false);
    }
  }

  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">Chat provider</h3>
        <Badge tone={d.configured ? (d.reachable ? "success" : "destructive") : "muted"}>
          {!d.configured ? "service not wired" : d.reachable ? "service online" : "service offline"}
        </Badge>
        {d.embed_model && <Badge tone="muted">embed: {d.embed_model}</Badge>}
      </div>
      <p className="text-sm text-muted-foreground">
        <strong>extractive</strong> = grounded excerpts, no LLM (fully offline, default).{" "}
        <strong>openai</strong> = an OpenAI-compatible endpoint (e.g. a local Ollama). The API key
        stays in the AI service's env — never stored here.
      </p>
      {!canWrite && (
        <p className="text-sm text-muted-foreground">
          Only a super admin can change where patient data is sent.
        </p>
      )}
      <label className="block text-sm font-medium">
        Provider
        <select
          className="mt-1 block w-full rounded-md border bg-background px-2 py-1.5 text-sm"
          value={p}
          disabled={!canWrite}
          onChange={(e) => setProvider(e.target.value)}
        >
          <option value="extractive">extractive (offline excerpts)</option>
          <option value="openai">openai-compatible (LLM)</option>
        </select>
      </label>
      {p === "openai" && (
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block text-sm font-medium">
            Base URL
            <Input
              className="mt-1"
              value={bu}
              disabled={!canWrite}
              placeholder="http://host.docker.internal:11434/v1"
              onChange={(e) => setBaseUrl(e.target.value)}
            />
          </label>
          <label className="block text-sm font-medium">
            Model
            <Input
              className="mt-1"
              value={m}
              disabled={!canWrite}
              placeholder="llama3.1"
              onChange={(e) => setModel(e.target.value)}
            />
          </label>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={save} disabled={busy || !canWrite}>
          {busy ? "Saving…" : "Save"}
        </Button>
        {canWrite && (
          <Button variant="outline" onClick={test} disabled={testing || !d.configured}>
            {testing ? "Testing…" : "Test connection"}
          </Button>
        )}
      </div>
      {saveError && (
        <p role="alert" className="text-sm text-destructive">
          {saveError}
        </p>
      )}
      {testResult && (
        <div
          className={`rounded-md border p-3 text-sm ${
            testResult.ok ? "border-success/40 bg-success/5" : "border-destructive/40 bg-destructive/5"
          }`}
        >
          <p className="font-medium">
            {testResult.ok ? "✓ Connected" : "✗ Failed"}
            {testResult.latency_ms > 0 && (
              <span className="ml-2 font-normal text-muted-foreground">{testResult.latency_ms} ms</span>
            )}
          </p>
          <p className="mt-1 whitespace-pre-wrap text-muted-foreground">
            {testResult.ok ? testResult.answer : testResult.error}
          </p>
        </div>
      )}
    </Card>
  );
}
