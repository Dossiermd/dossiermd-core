/**
 * The signed-in operator's OWN security notices: fixed kinds and times only,
 * never another operator's notices and never patient context.
 */
import { Card, EmptyState } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { useLoad } from "@/lib/useLoad";

export const NOTICE_LABELS: Record<string, string> = {
  signin: "New sign-in to the operator console",
  refresh_reuse: "A reused session was blocked and signed out",
  factor_reset: "Your operator passkey was reset",
  role_change: "Your operator role changed",
  password_change: "Your operator password was changed",
  passkey_added: "A passkey was added to your account",
  passkey_removed: "A passkey or phone was removed from your account",
  phone_added: "A phone was paired with your account",
};

export function SecurityNotices() {
  const notices = useLoad(() => api.securityNotices());
  return (
    <Card className="mt-4 space-y-2">
      <h2 className="font-semibold">Your security notices</h2>
      {notices.error && (
        <p role="alert" className="text-sm text-destructive">
          Couldn't load your security notices.
        </p>
      )}
      {notices.data && notices.data.length === 0 && <EmptyState title="No security notices" />}
      {notices.data && notices.data.length > 0 && (
        <ul className="divide-y divide-border text-sm">
          {notices.data.map((notice) => (
            <li key={notice.id} className="flex flex-wrap justify-between gap-2 py-2">
              <span>{NOTICE_LABELS[notice.kind] ?? "Security notice"}</span>
              <span className="text-muted-foreground">{formatDateTime(notice.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
