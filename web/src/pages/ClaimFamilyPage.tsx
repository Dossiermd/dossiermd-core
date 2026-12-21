import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { AuthLayout } from "@/components/AuthLayout";
import { reauthErrorMessage, REAUTH_PASSKEY_NOTE } from "@/components/ReauthFields";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Spinner } from "@/components/ui/feedback";
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError } from "@/lib/api";
import { reauthFactorMessage } from "@/lib/authMessages";
import { claimRestoredFamily, parseClaimFragment } from "@/lib/opaqueAccount";
import { useReauthPasskey } from "@/lib/useReauthPasskey";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

export const CLAIM_LINK_INVALID =
  "This link doesn't work any more. Ask the person who runs this server for a new one.";
export const CLAIM_REPLACE_REFUSED =
  "Your current family has other logins, so it can't be replaced. Use an account whose family is yours alone.";

/** The copy for what the claim can refuse with; the server's text is never shown for a code. */
export function claimError(err: unknown): string {
  if (err instanceof ApiError) {
    const code = (err.detail as { code?: unknown } | null | undefined)?.code;
    if (code === "family_claim_invalid") return CLAIM_LINK_INVALID;
    if (code === "family_claim_replace_refused") return CLAIM_REPLACE_REFUSED;
    if (code === "family_claim_proof_invalid") return "That recovery phrase doesn't match this family.";
    if ([400, 403].includes(err.status) && /password/i.test(err.message)) return "That password didn't match.";
    const factorMessage = reauthFactorMessage(err);
    if (factorMessage) return factorMessage;
    if (err.status === 429) return err.message;
  }
  if (err instanceof Error && err.name === "PasswordProofRefusal") return err.message;
  if (err instanceof Error && /recovery phrase/i.test(err.message)) return err.message;
  return reauthErrorMessage(err) ?? "Couldn't open the restored family. Nothing was changed. Try again.";
}

/**
 * Opens a family restored from a backup with the operator's one-time link
 * (`#family=<id>&token=<token>`, printed by `dossiermd claim-link`). The person types the
 * family's recovery phrase, which only this browser reads, and confirms with their password.
 * One account holds one family, so the restored family replaces the one this account holds now.
 */
export function ClaimFamilyPage() {
  const linkRef = useRef<ReturnType<typeof parseClaimFragment> | undefined>(undefined);
  if (linkRef.current === undefined) {
    linkRef.current = typeof window === "undefined" ? null : parseClaimFragment(window.location.hash);
  }
  const link = linkRef.current;
  // The token leaves the address bar and the history entry at once.
  useEffect(() => {
    if (typeof window !== "undefined" && window.location.hash) {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
  }, []);

  const { user, refreshUser } = useAuth();
  const { setActiveUnitId } = useUnit();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const current = user?.units?.[0];
  const [phrase, setPhrase] = useState("");
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const twofa = useQuery({ queryKey: ["twofa-status"], queryFn: () => api.twofaStatus(), enabled: !!link });
  const passkey = useReauthPasskey(twofa.data?.enabled, current?.id);

  if (!link) {
    return (
      <AuthLayout title="This link is incomplete" subtitle="Open the whole link you were sent.">
        <Card>
          <CardContent className="pt-5 text-sm text-muted-foreground">
            <p>
              If you had to sign in first, open the link again now. It works once, for 24 hours; if it
              has run out, ask the person who runs this server for a new one.
            </p>
          </CardContent>
        </Card>
      </AuthLayout>
    );
  }

  const ready = !!current && phrase.trim() !== "" && password !== "" && typed === "DELETE" && !twofa.isLoading;
  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!ready || busy || !user || !current) return;
    setBusy(true);
    setError(null);
    try {
      const done = await claimRestoredFamily({
        familyId: link.familyId,
        token: link.token,
        replaceFamilyId: current.id,
        email: user.email,
        password,
        phrase,
        secondFactor: async () => ({
          totp_code: twofa.data?.enabled ? totpCode || undefined : undefined,
          ...(await passkey.proof()),
        }),
      });
      // The old family is gone: nothing cached under it is safe to keep.
      qc.clear();
      setActiveUnitId(done.family_id);
      await refreshUser();
      navigate("/", { replace: true });
    } catch (err) {
      passkey.learn(err);
      setError(claimError(err));
    } finally {
      setBusy(false);
      setPassword("");
    }
  };

  return (
    <AuthLayout
      title="Open a restored family"
      subtitle="Use the recovery phrase that was saved for this family."
    >
      <Card>
        <CardContent className="pt-5">
          <form onSubmit={submit} className="space-y-4">
            <p role="note" className="rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm">
              {current ? (
                <>
                  The restored family replaces <strong>{current.name}</strong>, the family your account
                  holds now. Its people, records and documents are deleted for good. Export an archive
                  first if you want a copy.
                </>
              ) : (
                "Loading your account…"
              )}
            </p>
            <Field
              label="Recovery phrase"
              htmlFor="claim-phrase"
              hint="The restored family's 24 words. They stay on this device."
            >
              <textarea
                id="claim-phrase"
                required
                rows={3}
                autoComplete="off"
                spellCheck={false}
                className="flex w-full rounded-xl border border-input bg-card px-3 py-2 text-sm shadow-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                value={phrase}
                onChange={(e) => setPhrase(e.target.value)}
              />
            </Field>
            <Field label="Your password" htmlFor="claim-password">
              <Input
                id="claim-password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            {twofa.data?.enabled && (
              <Field label="Authenticator code" htmlFor="claim-totp">
                <Input
                  id="claim-totp"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={totpCode}
                  onChange={(e) => setTotpCode(e.target.value)}
                />
              </Field>
            )}
            {passkey.needed && <p className="text-sm text-muted-foreground">{REAUTH_PASSKEY_NOTE}</p>}
            <Field label='Type "DELETE" to confirm' htmlFor="claim-confirm">
              <Input
                id="claim-confirm"
                autoComplete="off"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
              />
            </Field>
            <FormError message={error} />
            <Button type="submit" variant="destructive" className="w-full" disabled={!ready || busy}>
              {busy && <Spinner className="size-4 text-primary-foreground" />}
              Replace my family with the restored one
            </Button>
          </form>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
