import { KeyRound, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { PageHeader } from "@/components/AdminShell";
import { useStepUp } from "@/components/OperatorStepUp";
import { toast } from "@/components/Toast";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Modal,
  Select,
  Spinner,
} from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import type { AdminAccount } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";
import { useAuth } from "@/providers/AuthProvider";

const ROLES = ["support", "admin", "super_admin"];

type Confirm = ReturnType<typeof useStepUp>;

export const RESET_DONE = "Passkey reset. Use the CLI enrollment code to add a new passkey.";

function AdminEditor({
  admin,
  isSelf,
  onClose,
  onSaved,
  confirm,
}: {
  admin: AdminAccount | "new";
  isSelf: boolean;
  onClose: () => void;
  onSaved: () => void;
  confirm: Confirm;
}) {
  const isNew = admin === "new";
  const [email, setEmail] = useState(isNew ? "" : admin.email);
  const [displayName, setDisplayName] = useState(isNew ? "" : admin.display_name);
  const [role, setRole] = useState<string>(isNew ? "admin" : admin.role);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      // Each save needs a fresh passkey confirmation for exactly this operator change.
      const done = isNew
        ? await confirm("operator_manage", "instance", "create this operator", (receipt) =>
            api.createAdmin({ email, password, display_name: displayName, role }, receipt),
          )
        : await confirm("operator_manage", admin.id, "change this operator", (receipt) =>
            api.updateAdmin(
              admin.id,
              { display_name: displayName, role, ...(password ? { password } : {}) },
              receipt,
            ),
          );
      if (done === undefined) return; // cancelled: nothing was sent
      toast(isNew ? `Created operator ${email}` : `Updated ${admin.email}`);
      onSaved();
      onClose();
    } catch (e) {
      // A refused password carries the server's own sentence (the shared password policy).
      setError(e instanceof ApiError ? (e.detailMessage ?? e.message) : "Save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title={isNew ? "New operator" : `Edit ${admin.email}`} onClose={onClose}>
      <div className="space-y-4">
        {isNew && (
          <Field label="Email" htmlFor="aemail">
            <Input
              id="aemail"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </Field>
        )}
        <Field label="Display name" htmlFor="aname">
          <Input id="aname" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
        </Field>
        <Field label="Role" htmlFor="arole">
          <Select id="arole" value={role} onChange={(e) => setRole(e.target.value)}>
            {ROLES.map((r) => (
              <option key={r} value={r}>
                {r.replace("_", " ")}
              </option>
            ))}
          </Select>
        </Field>
        {isSelf ? (
          <p className="text-sm text-muted-foreground">
            Change your own password on the{" "}
            <Link to="/account" className="underline">
              Your account
            </Link>{" "}
            page.
          </p>
        ) : (
          <Field
            label={isNew ? "Password" : "New password (optional)"}
            htmlFor="apw"
            hint="Use 12 to 256 characters. Avoid common passwords and the operator's name or email."
          >
            <Input
              id="apw"
              type="password"
              maxLength={256}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
            />
          </Field>
        )}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={save}
            disabled={busy || (isNew && (!email || password.length < 12))}
          >
            {busy ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

export function AdminsPage() {
  const { admin: me } = useAuth();
  const { data, loading, error, reload } = useLoad(() => api.listAdmins());
  const [editing, setEditing] = useState<AdminAccount | "new" | null>(null);
  const stepUp = useStepUp();

  async function toggleActive(a: AdminAccount) {
    try {
      const done = await stepUp(
        "operator_manage",
        a.id,
        a.is_active ? "deactivate this operator" : "activate this operator",
        (receipt) => api.updateAdmin(a.id, { is_active: !a.is_active }, receipt),
      );
      if (done !== undefined) reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Update failed", "error");
    }
  }
  async function remove(a: AdminAccount) {
    if (!window.confirm(`Remove operator ${a.email}?`)) return;
    try {
      const done = await stepUp("operator_manage", a.id, "remove this operator", (receipt) =>
        api.deleteAdmin(a.id, receipt).then(() => true),
      );
      if (done === undefined) return;
      toast(`Removed ${a.email}`);
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Delete failed", "error");
    }
  }
  async function resetPasskey(a: AdminAccount) {
    if (!window.confirm(`Reset the passkey of ${a.email}? They are signed out everywhere.`)) return;
    try {
      const done = await stepUp(
        "operator_factor_reset",
        a.id,
        "reset this operator's passkey",
        (receipt) => api.resetAdminFactor(a.id, receipt).then(() => true),
      );
      if (done === undefined) return;
      toast(RESET_DONE);
      reload();
    } catch (e) {
      toast(e instanceof ApiError ? e.message : "Reset failed", "error");
    }
  }

  return (
    <>
      <PageHeader
        title="Operators"
        subtitle="Admin-console accounts (separate from patient logins)."
        action={
          <Button onClick={() => setEditing("new")}>
            <Plus className="size-4" /> New operator
          </Button>
        }
      />
      {loading && <Spinner />}
      {error && <EmptyState title="Couldn't load operators" hint={error} />}
      {data && (
        <Card className="divide-y divide-border p-0">
          {data.map((a) => (
            <div key={a.id} className="flex flex-wrap items-center gap-3 p-4">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-medium">{a.display_name}</span>
                  <Badge tone="primary">{a.role.replace("_", " ")}</Badge>
                  {a.is_active ? (
                    <Badge tone="success">active</Badge>
                  ) : (
                    <Badge tone="destructive">deactivated</Badge>
                  )}
                  {me?.id === a.id && <Badge>you</Badge>}
                </div>
                <div className="truncate text-sm text-muted-foreground">
                  {a.email} · last login {formatDateTime(a.last_login_at)}
                </div>
              </div>
              <div className="flex items-center gap-1">
                <Button
                  variant="ghost"
                  className="px-2"
                  aria-label={`Edit ${a.display_name}`}
                  onClick={() => setEditing(a)}
                >
                  <Pencil className="size-4" aria-hidden />
                </Button>
                {me?.id !== a.id && (
                  <>
                    <Button variant="outline" onClick={() => toggleActive(a)}>
                      {a.is_active ? "Deactivate" : "Activate"}
                    </Button>
                    <Button variant="outline" onClick={() => resetPasskey(a)}>
                      <KeyRound className="size-4" aria-hidden /> Reset passkey
                    </Button>
                    <Button
                      variant="ghost"
                      className="px-2 text-destructive"
                      aria-label={`Remove ${a.display_name}`}
                      onClick={() => remove(a)}
                    >
                      <Trash2 className="size-4" aria-hidden />
                    </Button>
                  </>
                )}
              </div>
            </div>
          ))}
        </Card>
      )}
      {editing && (
        <AdminEditor
          admin={editing}
          isSelf={editing !== "new" && editing.id === me?.id}
          onClose={() => setEditing(null)}
          onSaved={reload}
          confirm={stepUp}
        />
      )}
    </>
  );
}
