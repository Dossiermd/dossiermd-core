import { Search } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "@/components/AdminShell";
import { OwnerlessFamilies } from "@/components/OwnerlessFamilies";
import { toast } from "@/components/Toast";
import {
  Badge, Button, Card, EmptyState, Field, Input, Modal, Spinner, Textarea,
} from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { Schemas } from "@/lib/schema";
import { useLoad } from "@/lib/useLoad";
import type { PatientUser } from "@/lib/types";
import { useRoleAtLeast } from "@/providers/AuthProvider";
import { useStepUp } from "@/components/OperatorStepUp";

export function PatientUsersPage() {
  const stepUp = useStepUp();
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const canWrite = useRoleAtLeast("admin");
  const canErase = useRoleAtLeast("super_admin");
  const { data, loading, error, reload } = useLoad(() => api.listPatientUsers(query), [query]);
  const [busy, setBusy] = useState<string | null>(null);
  const [eraseTarget, setEraseTarget] = useState<PatientUser | null>(null);
  const [reason, setReason] = useState("");
  const [erasing, setErasing] = useState(false);
  const [eraseError, setEraseError] = useState<string | null>(null);
  const [eraseResult, setEraseResult] = useState<Schemas["AdminEraseOut"] | null>(null);

  function closeErase() {
    if (erasing) return;
    setEraseTarget(null);
    setReason("");
    setEraseError(null);
  }

  async function erase() {
    if (!eraseTarget || !reason.trim() || erasing) return;
    setErasing(true);
    setEraseError(null);
    setEraseResult(null);
    try {
      const target = eraseTarget.id;
      // Erasure has its own confirmation, never a deactivation one.
      const result = await stepUp("patient_erase", target, "delete this account", (receipt) =>
        api.erasePatient(target, { reason: reason.trim() }, receipt),
      );
      if (result === undefined) return; // cancelled: nothing was sent
      setEraseResult(result);
      toast(`Deletion accepted · request ${result.request_id}`);
      setEraseTarget(null);
      setReason("");
      reload();
    } catch (e) {
      setEraseError(e instanceof ApiError ? e.message : "Erasure failed");
    } finally {
      setErasing(false);
    }
  }

  async function toggle(id: string, active: boolean) {
    setBusy(id);
    try {
      const done = await stepUp(
        "destructive",
        id,
        active ? "reactivate this account" : "deactivate this account",
        (receipt) => api.setPatientActive(id, active, receipt),
      );
      if (done === undefined) return;
      toast(active ? "Account reactivated" : "Account deactivated");
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Update failed", "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        title="Patient users"
        subtitle="Login accounts on this instance. Deactivating ends their sessions immediately."
      />
      <form
        className="mb-4 flex max-w-sm gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          setQuery(q.trim());
        }}
      >
        <Input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search email or name…"
        />
        <Button variant="outline" type="submit">
          <Search className="size-4" />
        </Button>
      </form>

      {eraseResult && (
        <Card className="mb-4 text-sm">
          <p>Deletion accepted · request {eraseResult.request_id}</p>
        </Card>
      )}
      <div role="status">
        {!!eraseResult?.ownerless_families?.length && (
          <Card className="mb-4 text-sm">
            <p>Families without an owner: {eraseResult.ownerless_families.join(", ")}</p>
          </Card>
        )}
      </div>
      {canErase && data && <OwnerlessFamilies refresh={data} />}
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load users" hint={error} />}
      {data && data.length === 0 && <EmptyState title="No users found" />}
      {data && data.length > 0 && (
        <Card className="divide-y divide-border p-0">
          {data.map((u) => (
            <div key={u.id} className="flex flex-wrap items-center gap-3 p-4">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-medium">{u.display_name}</span>
                  {u.is_superuser && <Badge tone="primary">legacy superuser</Badge>}
                  {u.erasure_pending ? (
                    <Badge tone="destructive">Deleting…</Badge>
                  ) : u.is_active ? (
                    <Badge tone="success">active</Badge>
                  ) : (
                    <Badge tone="destructive">deactivated</Badge>
                  )}
                </div>
                <div className="truncate text-sm text-muted-foreground">
                  {u.email} {!u.email_verified && <Badge tone="warning">Unverified</Badge>} · joined{" "}
                  {formatDateTime(u.created_at)}
                </div>
              </div>
              {canWrite && !u.erasure_pending && (
                <Button
                  variant={u.is_active ? "outline" : "primary"}
                  disabled={busy === u.id}
                  onClick={() => toggle(u.id, !u.is_active)}
                >
                  {u.is_active ? "Deactivate" : "Reactivate"}
                </Button>
              )}
              {canErase && (
                <Button
                  variant="destructive"
                  disabled={busy !== null || u.erasure_pending}
                  onClick={() => setEraseTarget(u)}
                >
                  Erase account
                </Button>
              )}
            </div>
          ))}
        </Card>
      )}
      {eraseTarget && (
        <Modal title="Erase account" onClose={closeErase}>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              void erase();
            }}
          >
            <p className="break-words text-sm">
              Erase the login for {eraseTarget.email} and families where it is the only login.
              Records in shared families stay with those families. Access ends immediately;
              deletion finishes in the background. This cannot be undone.
            </p>
            <Field
              label="Reason"
              htmlFor="erase-reason"
              hint="Required for the audit log. Use a case reference; omit personal or health details."
            >
              <Textarea
                id="erase-reason"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                required
                maxLength={500}
                rows={3}
                autoFocus
                disabled={erasing}
              />
            </Field>
            {eraseError && <p role="alert" className="text-sm text-destructive">{eraseError}</p>}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={closeErase} disabled={erasing}>
                Cancel
              </Button>
              <Button type="submit" variant="destructive" disabled={erasing || !reason.trim()}>
                {erasing ? "Deleting…" : "Erase account"}
              </Button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
