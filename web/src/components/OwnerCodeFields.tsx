import { useEffect, useId, useState } from "react";
import { Button } from "./ui/button";
import { Field } from "./ui/label";
import { Input } from "./ui/input";
import { EMAIL_ALTERNATIVE } from "@/lib/authMessages";
import type { useOwnerAdmission } from "@/lib/useOwnerAdmission";

/** One admission-code control for sign-in and credential dialogs; never a factor input. */
export function OwnerCodeFields({ owner, disabled = false, factorInput = false, centered = false }: { owner: ReturnType<typeof useOwnerAdmission>; disabled?: boolean; factorInput?: boolean; centered?: boolean }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState("");
  useEffect(() => { setCode(""); setOpen(false); }, [owner.scope]);
  return <div className="space-y-2">
    <div className={centered ? "flex flex-wrap justify-center gap-x-5" : "flex flex-wrap gap-x-5"}>
      <Button type="button" variant="link" className="px-0" disabled={disabled || owner.busy || !owner.retry.canRetry("mail")} onClick={() => void owner.request()}>Email me a sign-in link</Button>
      <Button type="button" variant="link" className="px-0" disabled={disabled || owner.busy} onClick={() => setOpen(true)}>Enter sign-in code</Button>
    </div>
    {open && <>
      <p className="text-sm text-muted-foreground">{EMAIL_ALTERNATIVE}</p>
      <Field label="Sign-in code" htmlFor={id}><Input id={id} value={code} autoComplete="off" maxLength={64} disabled={disabled || owner.busy} onChange={e => setCode(e.target.value)} /></Field>
      <Button type="button" variant="outline" disabled={disabled || owner.busy || !code || !owner.retry.canRetry("exchange")} onClick={() => { const proof = code; setCode(""); void owner.exchange(proof); }}>Continue</Button>
      <Button type="button" variant="ghost" onClick={() => { owner.clear(); setCode(""); setOpen(false); }}>Cancel sign-in code</Button>
    </>}
    {factorInput && owner.factorOffered && <Field label="Authenticator or recovery code (if enabled)" htmlFor={`${id}-factor`}><Input id={`${id}-factor`} autoComplete="one-time-code" value={owner.factorCode} onChange={e => owner.setFactorCode(e.target.value)} /></Field>}
    {owner.message && <p role="status" className="text-sm">{owner.message}</p>}
  </div>;
}
