import { useQuery } from "@tanstack/react-query";
import { Phone, Printer, ShieldAlert } from "lucide-react";
import type { ReactNode } from "react";
import { PollReadError } from "@/components/PollReadError";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { personRecordsQuery } from "@/lib/allRecords";
import { api } from "@/lib/api";
import {
  EMERGENCY_CAVEAT,
  EMERGENCY_PRIVATE_NOTE,
  EMERGENCY_RESOLVED,
  buildEmergencyCard,
  emergencyShareable,
  emergencyUnreadLine,
  type EmergencyItem,
  type EmergencySection as Section,
} from "@/lib/emergencyCard";
import { useFeatureFlagState } from "@/lib/featureFlags";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { historyWindow } from "@/lib/historyPage";
import { escapeMarkupText } from "@/lib/outputEncoding";
import { notePrivateLeftOut } from "@/lib/privateOmitted";
import { mapReadState, readPresentation, sectionReadError, type ReadState } from "@/lib/readState";
import type { Member } from "@/lib/types";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { formatClock, formatDate, formatDateTime, today } from "@/lib/utils";

/**
 * The reads behind the emergency (ICE) card, and the one model (`lib/emergencyCard.ts`) every
 * output is drawn from: this file's card and printed sheet, and `EmergencyCardPage` with its QR.
 * TWINS: Android `ui/PersonScreen.kt` ↔ iOS `Screens/PersonSections.swift`.
 */
export function useEmergencyCard(familyId: string, member: Member) {
  useFormatPreferences();
  const flags = useFeatureFlagState();
  const enabled = !!familyId && !!member.id;
  // The page's own roster read, shared by key: it says whether the name and blood type are current.
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const records = useFeatureQuery([], { ...personRecordsQuery(familyId, member.id), enabled });
  const meds = useQuery({
    queryKey: ["supplements", familyId, member.id, "medication", "noted"],
    queryFn: () => notePrivateLeftOut("supplements", member.id,
      () => api.listSupplements(familyId, { member_id: member.id, kind: "medication" })),
    enabled,
  });
  const contacts = useFeatureQuery(["care_team"], {
    queryKey: ["care-providers", familyId, "member", member.id],
    queryFn: ({ signal }) =>
      historyWindow((page) => api.listCareProviders(familyId, { member_id: member.id }, page), signal),
    enabled,
  });
  const unchecked: ReadState<never> | null =
    flags.raw !== undefined ? null : { state: flags.status === "error" ? "unavailable" : "pending" };

  const saved = [members, records, meds, contacts]
    .map(readPresentation<unknown>)
    .filter((read) => read.failure && read.fact.state === "known")
    .map((read) => read.succeededAt);
  const savedAt = saved.some((at) => at === undefined) ? null : Math.min(...(saved as number[]));

  const card = buildEmergencyCard(member, {
    privateLeftOut: !!records.data?.privateLeftOut || !!meds.data?.privateLeftOut,
    records: mapReadState(readPresentation(records).fact, (read) => read.rows),
    medications: mapReadState(readPresentation(meds).fact, (read) => read.rows),
    contacts: unchecked ?? (flags.flag("care_team") ? readPresentation(contacts).fact : null),
    savedCopy: saved.length
      ? { at: savedAt === null ? null : formatDateTime(new Date(savedAt).toISOString()) } : null,
  }, { date: formatDate, time: formatClock, today: today() });

  const retry = (key: Section["key"]) => {
    if (key === "medications") void meds.refetch();
    else if (key !== "contacts") void records.refetch();
    else if (unchecked) void flags.retry();
    else void contacts.refetch();
  };
  return { card, retry };
}

/**
 * Emergency (ICE) card — the at-a-glance sheet a first responder or new clinician needs.
 * Composed from what's already recorded (nothing new is stored); printable as a wallet/fridge
 * sheet via a standalone print window so no page CSS interferes.
 */
export function EmergencyCard({ familyId, member }: { familyId: string; member: Member }) {
  const { card, retry } = useEmergencyCard(familyId, member);

  function printCard() {
    const esc = escapeMarkupText;
    const list = (items: EmergencyItem[]) =>
      `<ul>${items.map((item) => `<li>${esc(item.line)}</li>`).join("")}</ul>`;
    const muted = (text: string) => `<p class='muted'>${esc(text)}</p>`;
    const rows = (section: Section) => {
      if (section.read.state !== "known") return `<h2>${esc(section.title)}</h2>${muted(emergencyUnreadLine(section))}`;
      const { items, resolved, note } = section.read.value;
      return `<h2>${esc(section.title)}</h2>${items.length ? list(items) : muted(section.empty)}${note ? muted(note) : ""}${
        resolved.length ? `<h3>${esc(EMERGENCY_RESOLVED)}</h3>${list(resolved)}` : ""}`;
    };
    const html = `<!doctype html><html><head><title>Emergency card — ${esc(card.name)}</title>
<style>body{font:14px/1.5 system-ui,sans-serif;max-width:420px;margin:24px auto;padding:0 16px}
h1{font-size:18px;margin:0 0 2px}h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;margin:14px 0 4px;color:#555555}
h3{font-size:12px;margin:8px 0 4px;color:#555555}
ul{margin:0;padding-left:18px}p,li{margin:2px 0;overflow-wrap:anywhere}.muted{color:#666666}.head{border-bottom:2px solid #000;padding-bottom:8px}</style>
</head><body>
<div class="head"><h1>In case of emergency — ${esc(card.name)}</h1>
<p>${esc(card.identity)}</p>${card.provenance.map((line) => `<p><b>${esc(line)}</b></p>`).join("")}</div>
${card.sections.map(rows).join("\n")}
<p class="muted" style="margin-top:14px">${esc(EMERGENCY_CAVEAT)} Printed ${esc(formatDate(new Date().toISOString()))}.</p>
</body></html>`;
    const w = window.open("", "_blank", "width=480,height=640");
    if (w) {
      w.document.write(html);
      w.document.close();
      // Asked from here: the page's own policy stops an inline script in the sheet.
      w.print();
    }
  }

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0">
        <CardTitle className="flex items-center gap-2">
          <ShieldAlert className="size-4 text-muted-foreground" /> Emergency (ICE)
        </CardTitle>
        {/* Printable as soon as ANY section landed — the sheet names the ones that did not.
            TWIN: the phones' "Share as text". */}
        <Button variant="ghost" size="sm" onClick={printCard} disabled={!emergencyShareable(card)}>
          <Printer /> Print
        </Button>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div>
          <p>{card.identity}</p>
          {!member.blood_type && (
            <p className="text-xs text-muted-foreground">Set the blood type in Edit details.</p>
          )}
          {card.provenance.map((line) => <p key={line} className="font-medium">{line}</p>)}
        </div>
        {card.sections.map((section) => (
          <div key={section.key}>
            <p className="text-[11px] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
              {section.title}
            </p>
            <EmergencySectionBody
              section={section}
              muted="text-muted-foreground"
              // `checking={false}`: re-reading a query with nothing cached puts it back to pending,
              // which swaps this notice for "Checking …".
              failed={<PollReadError message={sectionReadError(section.subject)} onRetry={() => retry(section.key)} checking={false} />}
            />
          </div>
        ))}
        <p className="text-xs text-muted-foreground">
          {EMERGENCY_CAVEAT}
          {card.includesPrivate && ` ${EMERGENCY_PRIVATE_NOTE}`}
        </p>
      </CardContent>
    </Card>
  );
}

/** One section's body on either web card. Only a read that LANDED may state an absence. */
export function EmergencySectionBody({ section, muted, failed }: {
  section: Section;
  /** The quiet text colour of the surface it is drawn on. */
  muted: string;
  failed: ReactNode;
}) {
  if (section.read.state === "unavailable") return <>{failed}</>;
  if (section.read.state === "pending") return <p className={muted}>Checking {section.subject}…</p>;
  const { items, resolved, note } = section.read.value;
  const list = (rows: EmergencyItem[]) => (
    <ul className="mt-1 list-disc break-words pl-5">
      {rows.map((item) => <li key={item.id}>{item.contact ? <ContactLine contact={item.contact} /> : item.line}</li>)}
    </ul>
  );
  return (
    <>
      {items.length ? list(items) : <p className={muted}>{section.empty}</p>}
      {note && <p className={muted}>{note}</p>}
      {resolved.length > 0 && (
        <div className="mt-2">
          <p className="font-medium">{EMERGENCY_RESOLVED}</p>
          {list(resolved)}
        </div>
      )}
    </>
  );
}

function ContactLine({ contact }: { contact: NonNullable<EmergencyItem["contact"]> }) {
  return (
    <>
      {contact.label}{" · "}
      {contact.href ? (
        <a
          href={contact.href}
          aria-label={`Call ${contact.name}, ${contact.phone}`}
          className="inline-flex items-baseline gap-1 font-semibold underline"
        >
          <Phone className="size-3 print:hidden" aria-hidden /> {contact.phone}
        </a>
      ) : contact.phone}
    </>
  );
}
