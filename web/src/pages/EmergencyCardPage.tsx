import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import QRCode from "qrcode";
import { AlertTriangle, ArrowLeft, Printer } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  EMERGENCY_CAVEAT,
  EMERGENCY_UNREADABLE,
  anyKnown,
  emergencyRead,
  emergencySectionError,
  mapEmergencyRead,
  type EmergencyRead,
} from "@/components/EmergencyCard";
import { LoadingScreen } from "@/components/ui/feedback";
import { ageInYears, formatAge, lifespan } from "@/lib/age";
import { api } from "@/lib/api";
import { ALLERGY_SEVERITY } from "@/lib/allergies";
import { PRIVATE_OMITTED_MESSAGE, PRIVATE_OMITTED_SHORT, usePrivateOmitted } from "@/lib/privateOmitted";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/** The card's age token (exported for tests): a deceased person's lifespan, never a
 *  present-day age; "77y" / "about 77y" for the living; "" when unknown. */
export function ageOf(m: Member | undefined): string {
  if (!m) return "";
  if (m.is_deceased) return lifespan(m) ?? "";
  const a = ageInYears(m, today());
  return a ? `${formatAge(a)}y` : "";
}

/** A print-ready, wallet-sized emergency medical card for one person — blood type, allergies,
 *  conditions, and current medications — plus an offline QR that encodes the same essentials
 *  (no URL, no server round-trip, so scanning it never reveals a link to their record). This is
 *  a standalone, chrome-free route (like /reports/print) so it prints cleanly. */
export function EmergencyCardPage() {
  const { memberId } = useParams();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId, memberId],
    queryFn: ({ signal }) => api.listRecords(familyId!, { member_id: memberId }, signal),
    enabled: !!familyId && !!memberId,
  });
  const meds = useQuery({
    queryKey: ["supplements", familyId, memberId, "medication"],
    queryFn: () => api.listSupplements(familyId!, { member_id: memberId, kind: "medication" }),
    enabled: !!familyId && !!memberId,
  });

  const leftOut = usePrivateOmitted(["records", "supplements"], memberId);

  const member = members.data?.find((m) => m.id === memberId);
  // A failed read is NOT an empty list. `(records.data ?? [])` printed "None recorded" from a
  // query that never answered — on the card and in the QR a paramedic scans. Per section,
  // so a failed medications read does not also hide the allergies that WERE read.
  // Resolved allergies (an `ended_on`) and finished courses are history, not what a paramedic
  // must act on — the same predicates as the inline card, Android and iOS. "Keep private"
  // medications DO stay: the ICE card is the one place they must not be hidden.
  const allergies = emergencyRead(records, (rows) =>
    rows.filter(
      (r) => (r.record_type === "allergy" || r.record_type === "intolerance") && !r.ended_on,
    ),
  );
  const conditions = emergencyRead(records, (rows) =>
    rows.filter((r) => r.record_type === "condition" && !r.ended_on),
  );
  // "Current" = the product-wide stack definition: active AND not a finished course.
  const medications = emergencyRead(meds, (rows) =>
    rows.filter((m) => m.active && !m.course_complete),
  );

  const bloodType = member?.blood_type ?? "—";
  // A paramedic scanning this cannot tell "absent" from "not asserted", so a section we could not
  // read says so rather than going silent. Silence reads as "nothing to say". The phrase is kept
  // short here on purpose: a QR's payload is its character budget.
  const qrLine = (label: string, read: EmergencyRead<string[]>, whenEmpty: string) => {
    if (read.state !== "known") return `${label}: ${EMERGENCY_UNREADABLE}`;
    return read.value.length ? `${label}: ${read.value.join("; ")}` : whenEmpty;
  };
  const qrText = [
    `EMERGENCY — ${member?.display_name ?? ""} ${ageOf(member)} Blood: ${bloodType}`,
    qrLine(
      "ALLERGIES",
      mapEmergencyRead(allergies, (rows) =>
        rows.map((a) => `${a.title}${a.details?.reaction ? ` (${a.details.reaction})` : ""}`),
      ),
      "ALLERGIES: none recorded",
    ),
    qrLine(
      "CONDITIONS",
      mapEmergencyRead(conditions, (rows) => rows.map((c) => c.title)),
      "",
    ),
    qrLine(
      "MEDS",
      mapEmergencyRead(medications, (rows) =>
        rows.map((m) => `${m.name}${m.dose ? ` ${m.dose}${m.dose_unit ?? ""}` : ""}`),
      ),
      "",
    ),
    leftOut ? PRIVATE_OMITTED_SHORT : "",
  ]
    .filter(Boolean)
    .join("\n");

  const [qrSrc, setQrSrc] = useState("");
  useEffect(() => {
    let alive = true;
    void QRCode.toDataURL(qrText, { margin: 1, width: 220 }).then((d) => alive && setQrSrc(d));
    return () => {
      alive = false;
    };
  }, [qrText]);

  if (!activeUnit || members.isLoading) return <LoadingScreen />;
  if (!member) {
    return (
      <div className="mx-auto max-w-md p-8 text-sm text-muted-foreground">
        Person not found. <Link to="/people" className="text-primary underline">Back to People</Link>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[560px] p-4 print:p-0">
      {/* Screen-only controls (hidden when printing) */}
      <div className="mb-4 flex items-center justify-between print:hidden">
        <Link
          to={`/people/${memberId}`}
          className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
        >
          <ArrowLeft className="size-4" /> Back to {member.display_name}
        </Link>
        {/* Printable as soon as ANY section landed. TWIN: Android's Share button. */}
        <button
          type="button"
          onClick={() => window.print()}
          disabled={!anyKnown(allergies, conditions, medications)}
          className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-semibold text-primary-foreground disabled:opacity-50"
        >
          <Printer className="size-4" /> Print card
        </button>
      </div>

      {/* The card itself — deliberately black-on-white with a red allergy band for legibility
          under any lighting, and self-contained so it prints as a wallet card. */}
      <div className="overflow-hidden rounded-xl border-2 border-black bg-white text-black">
        <div className="flex items-center justify-between border-b-2 border-black bg-black px-4 py-2 text-white">
          <span className="text-sm font-bold uppercase tracking-wide">Emergency Medical Card</span>
          <AlertTriangle className="size-5" aria-hidden />
        </div>
        <div className="flex gap-4 p-4">
          <div className="min-w-0 flex-1 space-y-3">
            <div>
              <p className="text-lg font-bold leading-tight">{member.display_name}</p>
              <p className="text-sm">
                {[ageOf(member), member.sex ? String(member.sex) : null].filter(Boolean).join(" · ")}
                {" · "}
                <span className="font-semibold">Blood type: {bloodType}</span>
              </p>
            </div>

            <Field title="Allergies" danger>
              <ReadBody
                read={allergies}
                subject="this person's allergies"
                onRetry={() => void records.refetch()}
              >
                {(rows) => (
                  <ul className="space-y-0.5">
                    {rows.map((a) => (
                      <li key={a.id} className="font-semibold">
                        {a.title}
                        {a.details?.severity && (
                          <span className="ml-1 font-normal">
                            — {ALLERGY_SEVERITY[a.details.severity]?.label ?? a.details.severity}
                          </span>
                        )}
                        {a.details?.reaction && (
                          <span className="ml-1 font-normal text-black/70">
                            ({a.details.reaction})
                          </span>
                        )}
                        {/* "Carries adrenaline auto-injector." — the treatment, named. TWIN:
                            Android `emergencySummary`, iOS `emergencySummary`. Deliberately not
                            in the QR, which stays terse enough to scan. */}
                        {a.body?.trim() && (
                          <span className="ml-1 font-normal"> — {a.body.trim()}</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </ReadBody>
            </Field>

            <Field title="Conditions">
              <ReadBody
                read={conditions}
                subject="this person's conditions"
                onRetry={() => void records.refetch()}
              >
                {(rows) => <span>{rows.map((c) => c.title).join(", ")}</span>}
              </ReadBody>
            </Field>

            <Field title="Current medications">
              <ReadBody
                read={medications}
                subject="this person's medications"
                onRetry={() => void meds.refetch()}
              >
                {(rows) => (
                  <ul className="space-y-0.5">
                    {rows.map((m) => (
                      <li key={m.id}>
                        {m.name}
                        {m.dose && (
                          <span className="text-black/70">
                            {" "}
                            {m.dose}
                            {m.dose_unit ?? ""}
                          </span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </ReadBody>
            </Field>
          </div>

          {qrSrc && (
            <div className="shrink-0 text-center">
              <img src={qrSrc} alt="Scannable emergency summary" width={110} height={110} />
              <p className="mt-1 max-w-[110px] text-[9px] leading-tight text-black/60">
                Scan for a text summary (offline)
              </p>
            </div>
          )}
        </div>
        {leftOut && <p className="px-4 pb-4 text-sm">{PRIVATE_OMITTED_MESSAGE}</p>}
        <p className="border-t border-black/20 px-4 py-1.5 text-[10px] text-black/50">
          {EMERGENCY_CAVEAT}
        </p>
      </div>
    </div>
  );
}

/** One field's body. Only a read that LANDED may render "None recorded". TWIN: Android
 *  `PersonScreen.kt` EmergencySection, `components/EmergencyCard.tsx` EmergencySection. */
function ReadBody<T>({
  read,
  subject,
  onRetry,
  children,
}: {
  read: EmergencyRead<T[]>;
  subject: string;
  onRetry: () => void;
  children: (value: T[]) => React.ReactNode;
}) {
  if (read.state === "unavailable")
    return (
      <span className="text-black/70">
        {emergencySectionError(subject)}{" "}
        <button type="button" onClick={onRetry} className="font-semibold underline print:hidden">
          Try again
        </button>
      </span>
    );
  if (read.state === "pending") return <span className="text-black/60">Checking {subject}…</span>;
  if (read.value.length === 0) return <span className="text-black/60">None recorded</span>;
  return <>{children(read.value)}</>;
}

function Field({
  title,
  children,
  danger,
}: {
  title: string;
  children: React.ReactNode;
  danger?: boolean;
}) {
  return (
    <div className={danger ? "rounded-md bg-red-600/10 p-2 ring-1 ring-red-600/40" : undefined}>
      <p
        className={`text-[11px] font-bold uppercase tracking-wide ${danger ? "text-red-700" : "text-black/60"}`}
      >
        {title}
      </p>
      <div className="text-sm">{children}</div>
    </div>
  );
}
