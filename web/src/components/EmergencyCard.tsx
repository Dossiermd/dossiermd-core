import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Printer, ShieldAlert } from "lucide-react";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { isAllergyRecord, allergySeverityRank } from "@/lib/allergies";
import { describeSchedule } from "@/lib/doseSchedule";
import { FREQUENCY_LABELS } from "@/lib/supplements";
import { escapeMarkupText } from "@/lib/outputEncoding";
import { api } from "@/lib/api";
import {
  anyKnown,
  mapReadState,
  readState,
  sectionReadError,
  type ReadState,
} from "@/lib/readState";
import { PRIVATE_OMITTED_MESSAGE, usePrivateOmitted } from "@/lib/privateOmitted";
import type { MedicalRecord, Member, Supplement } from "@/lib/types";
import { formatClock, formatDate } from "@/lib/utils";

/**
 * What we may honestly SAY about one of this card's reads — the generic `ReadState` from
 * `lib/readState.ts`, which grew out of this card. `(query.data ?? [])` collapses "still loading"
 * and "the read failed" into an empty list, and both ICE surfaces then printed that as "None
 * recorded" — to a paramedic, about a child on two inhalers and an adrenaline auto-injector.
 *
 * TWIN: Android `ui/design/ReadFact.kt` (Pending / Unavailable / Known) and `PersonScreen.kt`'s
 * `EmergencySummary`. A negative clinical claim may only ever be rendered from `known`.
 *
 * State is held PER SECTION, not per card: a failed medications read must not hide an allergy
 * that was read successfully. On the one card that exists for the moment nobody can ask the
 * patient, the withheld fact can be the one that matters.
 */
export type EmergencyRead<T> = ReadState<T>;

/** One line of a section, carrying the record's own id so two identical lines do not collide. */
export type EmergencyItem = { id: string; line: string };

/** The phrase for a section we could not read. ONE string. TWIN: Android/iOS `EMERGENCY_UNREADABLE`. */
export const EMERGENCY_UNREADABLE = "could not be read";

/**
 * The full line a PAYLOAD carries for such a section — the printed sheet, the QR, the shared text.
 * It is read OUTSIDE the app, by someone who may not have it, which is why it names the app.
 * The on-screen wording is `emergencySectionError` and is deliberately different.
 * TWIN: Android/iOS `EMERGENCY_UNREADABLE_LINE`.
 */
export const EMERGENCY_UNREADABLE_LINE = `${EMERGENCY_UNREADABLE} — check the DossierMD app or ask the patient/carer`;

/** On screen, when one section's read failed. TWIN: Android `design/ReadFact.kt ReadFactSection`. */
export const emergencySectionError = sectionReadError;

/** The card's one caveat. TWIN: Android `EMERGENCY_CAVEAT`, iOS `emergencyCaveat`. */
export const EMERGENCY_CAVEAT =
  "Composed from this family's own records — verify anything critical.";

/**
 * A react-query result in the vocabulary above — `readState`, under the name the ICE surfaces
 * already use. `isError` counts only when there is NO data: a failed background refetch over a
 * populated cache keeps rendering the allergies the user is looking at, under the caveat.
 */
export const emergencyRead = readState;

/** Derive from a known value; pending/unavailable pass through untouched — which is the point. */
export const mapEmergencyRead = mapReadState;

/** May the card be shared/printed at all? Yes as soon as ANY section landed — the payload names
 *  the ones that did not. TWIN: Android `EmergencySummary.anyKnown`, iOS `anyKnown`. */
export { anyKnown };

/**
 * Emergency (ICE) card — the at-a-glance sheet a first responder or new clinician
 * needs: blood type, active allergies (worst first), active conditions, and current
 * medications. Composed from what's already recorded (nothing new is stored); printable as a
 * wallet/fridge sheet via a standalone print window so no page CSS interferes.
 * TWIN: Android `ui/PersonScreen.kt` emergencySummary/EmergencySection.
 */
export function EmergencyCard({ familyId, member }: { familyId: string; member: Member }) {
  useFormatPreferences();
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, member.id],
    queryFn: ({ signal }) => api.listRecords(familyId, { member_id: member.id }, signal),
    enabled: !!familyId && !!member.id,
  });
  const leftOut = usePrivateOmitted(["records", "supplements"], member.id);
  const meds = useQuery({
    queryKey: ["supplements", familyId, member.id, "medication"],
    queryFn: () => api.listSupplements(familyId, { member_id: member.id, kind: "medication" }),
    enabled: !!familyId && !!member.id,
  });

  const medLine = (s: Supplement) =>
    [
      s.name,
      [s.dose, s.dose_unit].filter(Boolean).join(" "),
      // The readable schedule; a row that predates it keeps its coarse frequency label.
      s.schedule
        ? describeSchedule(s.schedule, formatClock)
        : (FREQUENCY_LABELS[s.frequency] ?? s.frequency),
    ]
      .filter(Boolean)
      .join(" · ");
  // `body` is where "Carries adrenaline auto-injector." lives. The allergies page already names
  // the treatment; on an ICE card every allergy's "what to do" matters more than anywhere else.
  // TWIN: Android `emergencySummary`, iOS `emergencySummary`.
  const allergyLine = (r: MedicalRecord) =>
    [r.title, r.details?.severity, r.details?.reaction, r.body?.trim() || null]
      .filter(Boolean)
      .join(" · ");

  const allergies = emergencyRead(records, (rows) =>
    rows
      .filter(isAllergyRecord)
      .filter((r) => r.member_id === member.id && !r.ended_on)
      .sort((a, b) => allergySeverityRank(b) - allergySeverityRank(a))
      .map((r) => ({ id: r.id, line: allergyLine(r) })),
  );
  // Active conditions — the field the standalone print route has had all along and this card
  // lacked, so the two ICE surfaces disagreed about what "everything we know" meant.
  const conditions = emergencyRead(records, (rows) =>
    rows
      .filter((r) => r.member_id === member.id && r.record_type === "condition" && !r.ended_on)
      .map((r) => ({ id: r.id, line: r.title })),
  );
  // "Current" = the product-wide stack definition: active AND not a finished course.
  const activeMeds = emergencyRead(meds, (rows) =>
    rows.filter((s) => s.active && !s.course_complete).map((s) => ({ id: s.id, line: medLine(s) })),
  );

  function printCard() {
    const esc = escapeMarkupText;
    // The printed sheet is driven by the same three reads as the card, so the two can never
    // disagree about whether an absence was verified.
    const rows = (title: string, read: EmergencyRead<EmergencyItem[]>) => {
      const body =
        read.state !== "known"
          ? `<p class='muted'>${esc(EMERGENCY_UNREADABLE_LINE)}</p>`
          : read.value.length
            ? `<ul>${read.value.map((i) => `<li>${esc(i.line)}</li>`).join("")}</ul>`
            : "<p class='muted'>None recorded</p>";
      return `<h2>${title}</h2>${body}`;
    };
    const html = `<!doctype html><html><head><title>Emergency card — ${esc(member.display_name)}</title>
<style>body{font:14px/1.5 system-ui,sans-serif;max-width:420px;margin:24px auto;padding:0 16px}
h1{font-size:18px;margin:0 0 2px}h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;margin:14px 0 4px;color:#555555}
ul{margin:0;padding-left:18px}p,li{margin:2px 0}.muted{color:#777777}.head{border-bottom:2px solid #000;padding-bottom:8px}</style>
</head><body>
<div class="head"><h1>In case of emergency — ${esc(member.display_name)}</h1>
<p>${[
      member.birth_year ? `Born ${member.birth_year}` : null,
      member.sex ? esc(member.sex) : null,
      member.blood_type ? `Blood type <b>${esc(member.blood_type)}</b>` : null,
    ]
      .filter(Boolean)
      .join(" · ")}</p></div>
${rows("Allergies", allergies)}
${rows("Conditions", conditions)}
${rows("Current medications", activeMeds)}
${leftOut ? `<p>${esc(PRIVATE_OMITTED_MESSAGE)}</p>` : ""}
<p class="muted">${esc(EMERGENCY_CAVEAT)} Printed ${esc(formatDate(new Date().toISOString()))}.</p>
<script>window.print()</script></body></html>`;
    const w = window.open("", "_blank", "width=480,height=640");
    if (w) {
      w.document.write(html);
      w.document.close();
    }
  }

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <ShieldAlert className="size-4 text-muted-foreground" /> Emergency (ICE)
        </CardTitle>
        {/* Printable as soon as ANY section landed — the sheet names the ones that did not.
            Withheld only when there is nothing behind it at all. TWIN: Android's Share button. */}
        <Button
          variant="ghost"
          size="sm"
          onClick={printCard}
          disabled={!anyKnown(allergies, conditions, activeMeds)}
        >
          <Printer /> Print
        </Button>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <span>
            Blood type:{" "}
            <b>{member.blood_type ?? "unknown"}</b>
            {!member.blood_type && (
              <span className="text-xs text-muted-foreground"> — set it in Edit details</span>
            )}
          </span>
          {member.birth_year && <span>Born {member.birth_year}</span>}
        </div>
        <EmergencySection
          title="Allergies"
          subject="this person's allergies"
          read={allergies}
          onRetry={() => void records.refetch()}
        />
        <EmergencySection
          title="Conditions"
          subject="this person's conditions"
          read={conditions}
          onRetry={() => void records.refetch()}
        />
        <EmergencySection
          title="Current medications"
          subject="this person's medications"
          read={activeMeds}
          onRetry={() => void meds.refetch()}
        />
        <p className="text-xs text-muted-foreground">{EMERGENCY_CAVEAT}</p>
      </CardContent>
    </Card>
  );
}

/**
 * One labelled section of the ICE card. One concept, one component — there are three of them,
 * and each answers for its own read.
 *
 * `subject` names the LIST, not the screen, because what an emergency reader needs to know is
 * WHICH claim is missing. TWIN: Android `PersonScreen.kt` EmergencySection.
 */
function EmergencySection({
  title,
  subject,
  read,
  onRetry,
}: {
  title: string;
  subject: string;
  read: EmergencyRead<EmergencyItem[]>;
  onRetry: () => void;
}) {
  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
        {title}
      </p>
      {read.state === "unavailable" ? (
        // `checking={false}`: re-reading a query with nothing cached puts it back to pending, which
        // swaps this notice for "Checking …" — it is never on screen while its re-read runs.
        <PollReadError
          message={emergencySectionError(subject)}
          onRetry={onRetry}
          checking={false}
        />
      ) : read.state === "pending" ? (
        <p className="text-muted-foreground">Checking {subject}…</p>
      ) : read.value.length ? (
        <ul className="mt-1 list-disc pl-5">
          {read.value.map((item) => (
            <li key={item.id}>{item.line}</li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground">None recorded</p>
      )}
    </div>
  );
}
