import { useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { toast } from "@/components/Toast";
import { Badge, Button, Card, EmptyState, Spinner } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";
import { useStepUp } from "@/components/OperatorStepUp";

export function ErasuresPage() {
  const stepUp = useStepUp();
  const { data, loading, error, reload } = useLoad(() => api.stuckErasures());
  const [busy, setBusy] = useState<string | null>(null);

  async function retry(id: string) {
    setBusy(id);
    try {
      const done = await stepUp("destructive", id, "retry this erasure", (receipt) =>
        api.retryErasure(id, receipt),
      );
      if (done === undefined) return;
      toast("Retry queued");
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Retry failed", "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        title="Erasures"
        subtitle="Requests and side effects that stopped after repeated failures. Fix the cause, then retry."
        action={
          <Button variant="outline" onClick={reload} disabled={loading}>Refresh</Button>
        }
      />
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load erasures" hint={error} />}
      {!loading && !error && data?.length === 0 && <EmptyState title="No stuck erasures" />}
      {!error && data && data.length > 0 && (
        <Card className="divide-y divide-border p-0">
          {data.map((row) => (
            <div key={row.id} className="flex flex-wrap items-center gap-3 p-4">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{row.scope}</span>
                  {row.kind && <Badge>{row.kind.replaceAll("_", " ")}</Badge>}
                  <Badge tone="destructive">{row.status}</Badge>
                </div>
                <div className="break-all font-mono text-xs">{row.id}</div>
                {row.kind && (
                  <div className="break-all text-xs text-muted-foreground">
                    Request {row.request_id}
                  </div>
                )}
                <div className="text-sm text-muted-foreground">
                  {row.attempts} attempts · Accepted {formatDateTime(row.accepted_at)}
                </div>
                {row.last_error && <p className="break-words text-sm">{row.last_error}</p>}
              </div>
              <Button variant="outline" disabled={busy !== null} onClick={() => retry(row.id)}>
                {busy === row.id ? "Retrying…" : "Retry"}
              </Button>
            </div>
          ))}
        </Card>
      )}
    </>
  );
}
