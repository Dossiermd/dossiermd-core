import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useContext, useEffect, useRef, useState } from "react";
import { FormWriteError } from "@/components/FormWriteError";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/feedback";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api, ApiError, LOCAL_PHI_CLEARED_EVENT, sessionEpoch } from "@/lib/api";
import {
  newMemberRelationship,
  NO_RELATIONSHIP,
  NO_RELATIONSHIP_LABEL,
  RELATION_OPTIONS,
  RELATIONSHIP_PLACEHOLDER,
  relationshipChoiceReady,
  relationshipPreview,
  relationshipRefusal,
  UNSELECTED_RELATIONSHIP,
} from "@/lib/relationships";
import { birthYearProblem } from "@/lib/lifeDates";
import type { BiologicalSex } from "@/lib/types";
import { today } from "@/lib/utils";
import { MEMBER_LIMIT_MESSAGE, quotaRefusalOf } from "@/lib/quotaMessages";
import { isDefiniteRefusal, useFormWrite } from "@/lib/useFormWrite";
import { useAuth } from "@/providers/AuthProvider";
import { StarterRecapContext, useReportDirty, useReportWritePending } from "./contexts";
import type { FollowUpProps } from "./followUps";

export const PEOPLE_LIMIT_COPY =
  "Your plan has reached its limit for people. You can remove someone or upgrade from Settings.";
/** A server that sells no plans has nothing to upgrade to. */
export const PEOPLE_LIMIT_NO_BILLING_COPY =
  "This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit.";

/** The limit sentence: the upgrade line only when the server sells plans (the usage read's
 *  `billing_enabled` in "billing" mode, as the phones' `showsBillingEntryPoints`). An unread usage
 *  promises no upgrade. TWIN: Android onboarding/RelativesStep.kt ↔ iOS OnboardingStepsLogic.swift. */
export function peopleLimitCopy(usage: { billing_enabled?: boolean; plan_summary?: { mode?: string } | null } | undefined): string {
  return usage?.billing_enabled === true && usage.plan_summary?.mode === "billing"
    ? PEOPLE_LIMIT_COPY
    : PEOPLE_LIMIT_NO_BILLING_COPY;
}

// The four common choices first, then the rest of the canonical list. A partner is not a close
// relative here (parents, siblings and children only).
const PRESET_LABELS = ["Mother", "Father", "Sister", "Brother"];
const CHOICES = [
  ...PRESET_LABELS.map((l) => RELATION_OPTIONS.find((o) => o.label === l)!),
  ...RELATION_OPTIONS.filter((o) => !PRESET_LABELS.includes(o.label) && o.relation !== "partner"),
];

type Body = Parameters<typeof api.createMember>[1];

/** Follow-up step: add close relatives (person + relationship to `self` in ONE request, as the
 *  wizard's MemberForm does), looping with "Add another" until "Done". */
export function RelativesStep({ familyId, self, onDone }: FollowUpProps) {
  const qc = useQueryClient();
  const { user } = useAuth();
  const epoch = sessionEpoch();
  const addRecap = useContext(StarterRecapContext);
  const usage = useQuery({
    queryKey: ["usage", familyId],
    queryFn: () => api.unitUsage(familyId),
    enabled: !!familyId,
  });
  const [name, setName] = useState("");
  // Nothing is preselected; "none" records the person with no relationship.
  const [term, setTerm] = useState(UNSELECTED_RELATIONSHIP);
  const [birthYear, setBirthYear] = useState("");
  const [yearFocused, setYearFocused] = useState(false);
  const [saved, setSaved] = useState<string[]>([]);
  const [justSaved, setJustSaved] = useState(false);
  useReportDirty(name.trim() !== "" || birthYear !== "" || term !== UNSELECTED_RELATIONSHIP);

  const write = useFormWrite<Body, Awaited<ReturnType<typeof api.createMember>>>({
    owner: { epoch, userId: user?.id ?? "", familyId, subjectId: self.id, endpoint: "members" },
    // Nothing was stored on a definite refusal: the typed values stay editable under the same key.
    correctable: isDefiniteRefusal,
    failureMessage: (failure) => {
      if (!(failure instanceof ApiError)) return null;
      if (isLimit(failure)) return PEOPLE_LIMIT_COPY;
      return [400, 403, 409].includes(failure.status) ? failure.message : relationshipRefusal(failure);
    },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createMember(
      snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key },
    ) }),
    onAcknowledged: (ack, snapshot) => {
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["relationships", familyId] });
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      const id = ack.outcome === "confirmed" ? ack.result?.id : undefined;
      addRecap({ kind: "relative", id, label: snapshot.body.display_name, href: id ? `/people/${id}` : "/people" });
      setSaved((s) => [...s, snapshot.body.display_name]);
      setJustSaved(true);
      reset();
    },
  });

  function reset() { setName(""); setTerm(UNSELECTED_RELATIONSHIP); setBirthYear(""); }
  const ownerScope = [familyId, self.id, user?.id, epoch].join(":");
  const previousScope = useRef(ownerScope);
  useEffect(() => {
    if (previousScope.current === ownerScope) return;
    previousScope.current = ownerScope;
    reset(); setSaved([]); setJustSaved(false);
  }, [ownerScope]);
  useEffect(() => {
    const clear = () => { reset(); setSaved([]); setJustSaved(false); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  useReportWritePending(write.snapshot !== null);
  useEffect(() => {
    if (!write.snapshot) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [write.snapshot]);

  const year = birthYear === "" ? null : Number(birthYear);
  const choiceReady =
    term === NO_RELATIONSHIP ||
    (CHOICES.some((o) => o.label === term) && relationshipChoiceReady(term, self.id, [self.id]));
  const yearProblem = birthYearProblem(birthYear, today());
  // A half-typed year isn't a mistake yet.
  const shownYearProblem = yearFocused && birthYear.length < 4 ? null : yearProblem;

  const submit = () => {
    if (write.editsLocked) return;
    if (!choiceReady) return;
    const opt = CHOICES.find((o) => o.label === term);
    const body: Body = {
      display_name: name.trim(),
      ...(opt?.sex ? { sex: opt.sex as BiologicalSex } : {}),
      ...(year !== null ? { birth_year: year } : {}),
      ...(opt
        ? { relationship: newMemberRelationship(opt, self.id, { shareParents: true, biological: true }) }
        : {}),
    };
    write.correct(body);
    void write.submit(body);
  };

  if (justSaved) {
    return (
      <div className="w-full space-y-3 text-left">
        <p role="status" className="flex items-center gap-1.5 text-sm">
          <Check className="size-4 text-sage" aria-hidden /> Added {saved[saved.length - 1]}.
          {saved.length > 1 && ` ${saved.length} relatives so far.`}
        </p>
        <div className="grid grid-cols-2 gap-3">
          <Button variant="outline" onClick={() => setJustSaved(false)}>Add another</Button>
          <Button onClick={onDone}>Done</Button>
        </div>
      </div>
    );
  }

  const limit = write.error?.startsWith(PEOPLE_LIMIT_COPY) ?? false;
  return (
    <div className="w-full space-y-3 text-left" aria-describedby={write.error ? "onboard-relatives-error" : undefined}>
      <fieldset disabled={write.busy} className="space-y-3">
        <Field label="Their name" htmlFor="ob-rel-name">
          <Input id="ob-rel-name" placeholder="e.g. Rose" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="Relationship to you" htmlFor="ob-rel-term">
            <Select id="ob-rel-term" value={term} onChange={(e) => setTerm(e.target.value)}>
              <option value={UNSELECTED_RELATIONSHIP} disabled>{RELATIONSHIP_PLACEHOLDER}</option>
              {CHOICES.map((o) => <option key={o.label} value={o.label}>{o.label}</option>)}
              <option value={NO_RELATIONSHIP}>{NO_RELATIONSHIP_LABEL}</option>
            </Select>
          </Field>
          <Field label="Birth year (optional)" htmlFor="ob-rel-by" error={shownYearProblem ?? undefined}>
            <Input id="ob-rel-by" type="number" inputMode="numeric" placeholder="1960" value={birthYear}
              aria-invalid={!!shownYearProblem || undefined}
              onFocus={() => setYearFocused(true)} onBlur={() => setYearFocused(false)} onChange={(e) => setBirthYear(e.target.value)} />
          </Field>
        </div>
        {choiceReady && (
          <p className="-mt-1 text-xs text-muted-foreground">
            {relationshipPreview(name, term, self.display_name, true)}
          </p>
        )}
      </fieldset>
      <Button className="w-full" onClick={submit} disabled={write.busy || !name.trim() || !!yearProblem || !choiceReady}>
        {write.busy ? <Spinner className="size-4 text-primary-foreground" /> : <Check />} Save
      </Button>
      {limit
        ? <p id="onboard-relatives-error" role="alert" className="text-sm text-destructive">{peopleLimitCopy(usage.data)}</p>
        : <FormWriteError id="onboard-relatives-error" write={write} onRetry={write.retry} />}
      {saved.length > 0 && <Button variant="ghost" className="w-full" onClick={onDone}>Done</Button>}
    </div>
  );
}

// The exact 409 member_limit_reached. TWIN: Android onboarding/RelativesStep.kt ↔ iOS
// Onboarding/OnboardingStepsLogic.swift.
function isLimit(failure: ApiError): boolean {
  return quotaRefusalOf(failure) === MEMBER_LIMIT_MESSAGE;
}
