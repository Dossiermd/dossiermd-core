import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Link2, Lock, Mail, Send, Trash2 } from "lucide-react";
import { type ReactNode, useCallback, useRef, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { CopyRow, copyQuiet } from "@/components/ui/copy-row";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Disclosure } from "@/components/ui/disclosure";
import { useAuthRetry } from "@/lib/useAuthRetry";
import { api, ApiError } from "@/lib/api";
import { withSharingAuth } from "@/lib/useRecentAuth";
import { getShareRecipients, rememberShareRecipient } from "@/lib/shareRecipients";
import type { Schemas } from "@/lib/schema";
import type { Member } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import { SHARE_PASSWORD_EMAIL_NOTE } from "@/lib/sharePasswords";
import {
  INTAKE_LINK_EXHAUSTED_MESSAGE,
  INTAKE_MAX_USES_INVALID_MESSAGE,
  intakeErrorMessage,
  intakeLinkExhausted,
  maxUsesHint,
  usageLine,
} from "@/lib/intakeMessages";

type IntakeLink = Schemas["IntakeLinkOut"];

const EXPIRY_OPTIONS = [
  { value: 1, label: "1 day" },
  { value: 7, label: "7 days" },
  { value: 14, label: "14 days" },
  { value: 30, label: "30 days" },
  { value: 90, label: "90 days" },
];

/** How many questionnaires one link accepts (the server's default and bounds). */
const DEFAULT_MAX_USES = 10;
const MAX_USES_LIMIT = 100;
/** A whole number from 1 to 100, else null. */
function parseMaxUses(value: string): number | null {
  if (!/^\d{1,3}$/.test(value.trim())) return null;
  const n = Number(value.trim());
  return n >= 1 && n <= MAX_USES_LIMIT ? n : null;
}

/**
 * Mint/manage a health-history intake link for one person — a relative with no account
 * opens it, fills in the questionnaire, and it lands in the family's review queue (never
 * applied directly). Password-protected by default; can be emailed. Mirrors
 * `ShareLinkDialog` / `ReportShareDialog`: the URL + one-time password are shown ONCE, and
 * existing active links are listed with a revoke action. Owner/admin only (server-gated).
 */
export function IntakeLinkDialog({
  familyId,
  member,
  trigger,
}: {
  familyId: string;
  member: Member;
  trigger?: ReactNode;
}) {
  useFormatPreferences();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  // Radix hears Escape on the document before the field does, so while the suggestions show,
  // Escape must close them and not the dialog.
  const suggestionsOpen = useRef(false);
  const trackSuggestions = useCallback((o: boolean) => { suggestionsOpen.current = o; }, []);
  const [days, setDays] = useState(14);
  const [email, setEmail] = useState("");
  const [recipients, setRecipients] = useState<string[]>(getShareRecipients);
  const [passwordProtect, setPasswordProtect] = useState(true);
  const [maxUses, setMaxUses] = useState(String(DEFAULT_MAX_USES));
  // The server refused the limit (422 at `max_uses`); cleared once the field changes.
  const [limitRefused, setLimitRefused] = useState(false);
  const [created, setCreated] = useState<IntakeLink | null>(null);
  // A busy security-check lane is a per-action wait; only an explicit tap retries.
  const admission = useAuthRetry(`intake-link|${familyId}|${member.id}`);

  const reset = () => {
    setEmail("");
    setPasswordProtect(true);
    setMaxUses(String(DEFAULT_MAX_USES));
    setLimitRefused(false);
    setCreated(null);
  };
  const limit = parseMaxUses(maxUses);

  const links = useQuery({
    queryKey: ["intake-links", familyId, member.id],
    queryFn: () => api.listIntakeLinks(familyId, member.id),
    enabled: open,
  });

  const create = useMutation({
    mutationFn: () =>
      withSharingAuth(familyId, (stepUp) => api.createIntakeLink(familyId, member.id, {
        expires_in_days: days,
        password_protect: passwordProtect,
        recipient_email: email.trim() || null,
        max_uses: limit ?? DEFAULT_MAX_USES,
      }, { stepUp })),
    onSuccess: (link) => {
      admission.clear("create");
      qc.invalidateQueries({ queryKey: ["intake-links", familyId, member.id] });
      rememberShareRecipient(email);
      setRecipients(getShareRecipients());
      setCreated(link);
      if (link.url) void copyQuiet(link.url);
      toast.success(link.emailed ? "Intake link created & emailed" : "Intake link created");
    },
    onError: (err) => {
      if (admission.record("create", err)) return;
      const mapped = err instanceof ApiError ? intakeErrorMessage(err.status, err.detail) : null;
      if (mapped === INTAKE_MAX_USES_INVALID_MESSAGE) setLimitRefused(true);
      toast.error(mapped ?? (err instanceof ApiError ? err.message : "Could not create link."));
    },
  });

  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeIntakeLink(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["intake-links", familyId, member.id] });
      toast.success("Link revoked");
    },
    onError: () => toast.error("Could not revoke link."),
  });

  const fmt = (iso: string) => formatDate(iso);
  const active = (links.data ?? []).filter((l) => !l.revoked_at);

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (!o) reset();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="outline" size="sm">
            <Send /> Send intake questionnaire
          </Button>
        )}
      </DialogTrigger>
      <DialogContent
        className="max-w-lg"
        onEscapeKeyDown={(event) => { if (suggestionsOpen.current) event.preventDefault(); }}
      >
        <DialogHeader>
          <DialogTitle>Send {member.display_name}'s intake questionnaire</DialogTitle>
          <DialogDescription>
            Create a secure link a relative can open — no account needed — to fill in a health
            history for {member.display_name}. Their answers land in your review queue; nothing is
            added until you approve it. Revoke the link anytime.
          </DialogDescription>
        </DialogHeader>

        <div className="mt-4 space-y-4">
          {created ? (
            <div className="space-y-3 rounded-md border bg-card p-3">
              <p className="text-sm font-medium">
                {created.emailed ? "Link created and emailed." : "Link created."}
              </p>
              {created.url && <CopyRow label="Link" value={created.url} wrap />}
              {created.password && <CopyRow label="Password" value={created.password} mono />}
              <p className="text-xs text-muted-foreground">
                {created.password
                  ? created.emailed
                    ? SHARE_PASSWORD_EMAIL_NOTE
                    : "Copy the link and password now — the password is shown only once. Share them with the recipient."
                  : "Copy the link now — it isn't shown again."}
              </p>
              <Button variant="outline" onClick={reset} className="w-full">
                Create another
              </Button>
            </div>
          ) : (
            <div className="space-y-3">
              <Field label="Link expires after" htmlFor="il-days">
                <Select id="il-days" value={String(days)} onChange={(e) => setDays(Number(e.target.value))}>
                  {EXPIRY_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              </Field>

              <Field
                label="Email to recipient (optional)"
                htmlFor="il-email"
                hint="We'll email them the link"
              >
                <div className="relative">
                  <Mail className="pointer-events-none absolute left-2.5 top-1/2 z-10 size-4 -translate-y-1/2 text-muted-foreground" />
                  <Combobox
                    id="il-email"
                    inputMode="email"
                    placeholder="relative@example.com"
                    value={email}
                    onChange={setEmail}
                    // Filtered here, so the recent addresses also show before anything is typed.
                    items={recipients
                      .filter((r) => r.toLowerCase().includes(email.trim().toLowerCase()))
                      .map((label) => ({ label }))}
                    filter={false}
                    highlightFirst={false}
                    onOpenChange={trackSuggestions}
                    className="pl-8"
                  />
                </div>
              </Field>

              <Disclosure>
                <Field
                  label="Maximum submissions"
                  htmlFor="il-max-uses"
                  hint={limit !== null ? maxUsesHint(limit) : undefined}
                  error={limit === null || limitRefused ? INTAKE_MAX_USES_INVALID_MESSAGE : undefined}
                >
                  <Input
                    id="il-max-uses"
                    type="number"
                    inputMode="numeric"
                    min={1}
                    max={MAX_USES_LIMIT}
                    step={1}
                    value={maxUses}
                    onChange={(e) => { setMaxUses(e.target.value); setLimitRefused(false); }}
                    aria-invalid={limit === null || limitRefused || undefined}
                  />
                </Field>
              </Disclosure>

              <label className="flex items-start gap-3 rounded-md border p-3">
                <Switch checked={passwordProtect} onCheckedChange={setPasswordProtect} className="mt-0.5" />
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-sm font-medium">
                    <Lock className="size-3.5" /> Password protect (recommended)
                  </span>
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    Generates a one-time password the recipient must enter to open the link — a
                    second layer beyond the unguessable URL.
                  </span>
                </span>
              </label>

              {admission.message("create") && (
                <p role="status" className="text-sm text-muted-foreground">{admission.message("create")}</p>
              )}
              <Button
                className="w-full"
                onClick={() => create.mutate()}
                disabled={create.isPending || !admission.canRetry("create") || limit === null}
              >
                {create.isPending ? <Spinner className="size-4 text-primary-foreground" /> : <Link2 />}
                {admission.label("create", "Create link")}
              </Button>
            </div>
          )}

          <div className="space-y-2">
            {active.length > 0 ? (
              <>
                <p className="px-1 text-xs text-muted-foreground">
                  For security, a link's URL &amp; password are only shown once when you create it —
                  revoke and create a new one if you've lost them.
                </p>
                {active.map((l) => (
                  <div key={l.id} className="space-y-2 rounded-md border bg-card p-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <p className="min-w-0 flex-1 text-xs text-muted-foreground">
                        Expires {fmt(l.expires_at)} · {usageLine(l.use_count, l.max_uses)}
                        {l.last_used_at ? ` · last ${fmt(l.last_used_at)}` : ""}
                      </p>
                      {l.password_protected && (
                        <Badge variant="outline" className="shrink-0 gap-1 font-normal">
                          <KeyRound className="size-3" /> Password
                        </Badge>
                      )}
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-8 shrink-0"
                        aria-label="Revoke link"
                        onClick={() => revoke.mutate(l.id)}
                      >
                        <Trash2 />
                      </Button>
                    </div>
                    {intakeLinkExhausted(l.use_count, l.max_uses) && (
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="min-w-0 flex-1 text-xs text-muted-foreground">{INTAKE_LINK_EXHAUSTED_MESSAGE}</p>
                        {/* A NEW link (new id and token) with the settings above; this one is never reset. */}
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => create.mutate()}
                          disabled={create.isPending || !admission.canRetry("create") || limit === null}
                        >
                          Create new link
                        </Button>
                      </div>
                    )}
                  </div>
                ))}
              </>
            ) : (
              <p className="py-2 text-center text-xs text-muted-foreground">No active links.</p>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
