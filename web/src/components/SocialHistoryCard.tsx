import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cigarette, Pencil } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import type { Member, SocialHistory } from "@/lib/types";
import { parseNumber, formatDecimalInput, formatDate, titleCase, today } from "@/lib/utils";

const SMOKING_LABELS: Record<string, string> = {
  never: "Never smoked",
  former: "Former smoker",
  current: "Current smoker",
};

/** Days since a former smoker's quit date — the streak that keeps quitting sticky. */
function smokeFreeDays(h: SocialHistory): number | null {
  if (h.smoking_status !== "former" || !h.smoking_quit_date) return null;
  const days = Math.floor(
    (Date.parse(`${today()}T00:00`) - Date.parse(`${h.smoking_quit_date}T00:00`)) / 86_400_000,
  );
  return days >= 0 ? days : null;
}

/**
 * The person-page "Social history" card: smoking status (with a smoke-free streak),
 * typical alcohol intake, and optional substance-use notes. Everything is Tier-1
 * encrypted; the drug-use notes additionally NEVER leave through reports/shares —
 * the card says so, so nobody has to wonder. TWIN (Android): a recorded follow-up.
 */
export function SocialHistoryCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const [editOpen, setEditOpen] = useState(false);
  const history = useQuery({
    queryKey: ["social-history", familyId, member.id],
    queryFn: () => api.getSocialHistory(familyId, member.id),
  });

  const h = history.data;
  const streak = h ? smokeFreeDays(h) : null;
  const empty =
    !h ||
    (!h.smoking_status &&
      h.alcohol_units_per_week == null &&
      !h.alcohol_notes &&
      !h.drug_use_notes);

  return (
    <SectionCard
      label="Social history"
      action={
        <WriteGate>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Edit social history for ${member.display_name}`}
            onClick={() => setEditOpen(true)}
          >
            <Pencil className="size-4" />
          </Button>
        </WriteGate>
      }
    >
      {history.isLoading ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : empty ? (
        <p className="text-sm text-muted-foreground">
          Smoking status, typical alcohol intake, and private substance-use notes — the
          "social history" every clinician asks about.
        </p>
      ) : (
        <div className="space-y-2 text-sm">
          {h?.smoking_status && (
            <div className="flex flex-wrap items-center gap-2">
              <Cigarette className="size-4 text-muted-foreground" aria-hidden />
              <span className="font-medium">
                {SMOKING_LABELS[h.smoking_status] ?? titleCase(h.smoking_status)}
              </span>
              {h.cigarettes_per_day != null && (
                <span className="text-muted-foreground">{h.cigarettes_per_day}/day</span>
              )}
              {h.smoking_years != null && (
                <span className="text-muted-foreground">{h.smoking_years} years</span>
              )}
              {streak != null && (
                <Badge variant="success">
                  {streak} day{streak === 1 ? "" : "s"} smoke-free
                </Badge>
              )}
            </div>
          )}
          {h?.smoking_quit_date && (
            <p className="text-xs text-muted-foreground">
              Quit {formatDate(h.smoking_quit_date)}
            </p>
          )}
          {h?.alcohol_units_per_week != null && (
            <p>
              <span className="font-medium">Alcohol:</span> {h.alcohol_units_per_week} units/week
              {h.alcohol_notes ? ` · ${h.alcohol_notes}` : ""}
            </p>
          )}
          {h?.drug_use_notes && (
            <div>
              <p className="whitespace-pre-wrap">{h.drug_use_notes}</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                Private — never included in reports or shares.
              </p>
            </div>
          )}
        </div>
      )}
      {h && (
        <EditSocialHistoryDialog
          open={editOpen}
          onOpenChange={setEditOpen}
          familyId={familyId}
          memberId={member.id}
          current={h}
        />
      )}
    </SectionCard>
  );
}

function EditSocialHistoryDialog({
  open,
  onOpenChange,
  familyId,
  memberId,
  current,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  familyId: string;
  memberId: string;
  current: SocialHistory;
}) {
  const qc = useQueryClient();
  const [status, setStatus] = useState(current.smoking_status ?? "");
  const [quitDate, setQuitDate] = useState(current.smoking_quit_date ?? "");
  const [cigsPerDay, setCigsPerDay] = useState(
    current.cigarettes_per_day != null ? formatDecimalInput(current.cigarettes_per_day) : "",
  );
  const [smokingYears, setSmokingYears] = useState(
    current.smoking_years != null ? formatDecimalInput(current.smoking_years) : "",
  );
  const [unitsPerWeek, setUnitsPerWeek] = useState(
    current.alcohol_units_per_week != null ? formatDecimalInput(current.alcohol_units_per_week) : "",
  );
  const [alcoholNotes, setAlcoholNotes] = useState(current.alcohol_notes ?? "");
  const [drugNotes, setDrugNotes] = useState(current.drug_use_notes ?? "");

  const invalid = [cigsPerDay, smokingYears, unitsPerWeek].some((raw) => raw.trim() !== "" && parseNumber(raw) == null);
  const save = useMutation({
    mutationFn: () =>
      api.putSocialHistory(familyId, memberId, {
        smoking_status: (status || null) as SocialHistory["smoking_status"],
        smoking_quit_date: status === "former" && quitDate ? quitDate : null,
        cigarettes_per_day: cigsPerDay.trim() === "" ? null : parseNumber(cigsPerDay),
        smoking_years: smokingYears.trim() === "" ? null : parseNumber(smokingYears),
        alcohol_units_per_week: unitsPerWeek.trim() === "" ? null : parseNumber(unitsPerWeek),
        alcohol_notes: alcoholNotes.trim() || null,
        drug_use_notes: drugNotes.trim() || null,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["social-history", familyId, memberId] });
      onOpenChange(false);
    },
    onError: () => toast.error("Could not save social history."),
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Social history</DialogTitle>
        </DialogHeader>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (!invalid) save.mutate();
          }}
        >
          <Field label="Smoking" htmlFor="sh-status">
            <Select id="sh-status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">Not recorded</option>
              <option value="never">Never smoked</option>
              <option value="former">Former smoker</option>
              <option value="current">Current smoker</option>
            </Select>
          </Field>
          {status === "former" && (
            <Field label="Quit date" htmlFor="sh-quit">
              <Input
                id="sh-quit"
                type="date"
                max={today()}
                value={quitDate}
                onChange={(e) => setQuitDate(e.target.value)}
              />
            </Field>
          )}
          {(status === "current" || status === "former") && (
            <div className="flex gap-2">
              <DecimalInput label="Cigarettes / day" id="sh-cigs" value={cigsPerDay} onChange={(raw) => setCigsPerDay(raw)} error={cigsPerDay.trim() && parseNumber(cigsPerDay) == null ? "Enter a number." : undefined} className="w-28" />
              <DecimalInput label="Years smoked" id="sh-years" value={smokingYears} onChange={(raw) => setSmokingYears(raw)} error={smokingYears.trim() && parseNumber(smokingYears) == null ? "Enter a number." : undefined} className="w-28" />
            </div>
          )}
          <DecimalInput aria-describedby="sh-units-context" label="Alcohol (units / week)" id="sh-units" value={unitsPerWeek} onChange={(raw) => setUnitsPerWeek(raw)} error={unitsPerWeek.trim() && parseNumber(unitsPerWeek) == null ? "Enter a number." : undefined} className="w-28" />
          <p id="sh-units-context" className="text-xs text-muted-foreground">A UK unit ≈ half a pint of beer or a small glass of wine. The AUDIT-C questionnaire on the Assessments page screens for problem drinking.</p>
          <Field label="Alcohol notes (optional)" htmlFor="sh-alc-notes">
            <Input
              id="sh-alc-notes"
              value={alcoholNotes}
              onChange={(e) => setAlcoholNotes(e.target.value)}
              maxLength={1000}
            />
          </Field>
          <Field
            label="Substance use (optional)"
            htmlFor="sh-drugs"
            hint="Encrypted like everything you record here — and NEVER included in physician reports or shares."
          >
            <textarea
              id="sh-drugs"
              className="min-h-20 w-full rounded-md border bg-background px-3 py-2 text-sm"
              value={drugNotes}
              onChange={(e) => setDrugNotes(e.target.value)}
              maxLength={4000}
            />
          </Field>
          <Button type="submit" className="w-full" disabled={invalid || save.isPending}>
            Save
          </Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
