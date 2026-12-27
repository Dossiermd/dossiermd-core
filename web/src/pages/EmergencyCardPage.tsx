import { useQuery } from "@tanstack/react-query";
import QRCode from "qrcode";
import { AlertTriangle, ArrowLeft, Printer } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { EmergencySectionBody, useEmergencyCard } from "@/components/EmergencyCard";
import { LoadingScreen } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import {
  EMERGENCY_CAVEAT,
  EMERGENCY_PRIVATE_NOTE,
  emergencyShareable,
  emergencyText,
} from "@/lib/emergencyCard";
import { sectionReadError } from "@/lib/readState";
import type { Member } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

/** The most text the code may carry and still scan from paper at the size it is drawn here. A
 *  longer card gets no code: one that left something out would read as complete. */
const QR_MAX_BYTES = 1_200;

/** A print-ready emergency card for one person, with an offline QR that holds the same text (no
 *  URL, so scanning it never reveals a link to their record). This is a standalone, chrome-free
 *  route (like /reports/print) so it prints cleanly. */
export function EmergencyCardPage() {
  const { memberId } = useParams();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const member = members.data?.find((m) => m.id === memberId);

  if (!activeUnit || members.isLoading) return <LoadingScreen />;
  if (!member) {
    return (
      <div className="mx-auto max-w-md p-8 text-sm text-muted-foreground">
        Person not found. <Link to="/people" className="text-primary underline">Back to People</Link>
      </div>
    );
  }
  // Their records are kept in the other family, so this one can't say what they have or don't have.
  if (member.linked_unit_name) {
    return (
      <div className="mx-auto max-w-md p-8 text-sm text-muted-foreground">
        {member.display_name}'s records are kept in {member.linked_unit_name}, so there is no emergency card here.{" "}
        <Link to={`/people/${member.id}`} className="text-primary underline">Back to {member.display_name}</Link>
      </div>
    );
  }
  return <EmergencySheet key={member.id} familyId={activeUnit.id} member={member} />;
}

/** The code for exactly this text, or null while it is drawn and when it can't be. */
function useQrCode(text: string | null) {
  const [drawn, setDrawn] = useState<{ text: string; src: string } | null>(null);
  useEffect(() => {
    if (text === null) return;
    let alive = true;
    // Level L leaves the largest squares for this much text.
    QRCode.toDataURL(text, { margin: 1, scale: 6, errorCorrectionLevel: "L" }).then(
      (src) => { if (alive) setDrawn({ text, src }); },
      () => { if (alive) setDrawn(null); },
    );
    return () => { alive = false; };
  }, [text]);
  // Never a code drawn from earlier facts beside the current ones.
  return drawn && drawn.text === text ? drawn.src : null;
}

function EmergencySheet({ familyId, member }: { familyId: string; member: Member }) {
  const { card, retry } = useEmergencyCard(familyId, member);
  const shareable = emergencyShareable(card);
  const text = emergencyText(card);
  const tooLong = new TextEncoder().encode(text).length > QR_MAX_BYTES;
  const qrSrc = useQrCode(shareable && !tooLong ? text : null);

  return (
    <div className="mx-auto max-w-[560px] p-4 print:p-0">
      {/* Screen-only controls (hidden when printing) */}
      <div className="mb-4 print:hidden">
        <div className="flex items-center justify-between gap-3">
          <Link
            to={`/people/${member.id}`}
            className="inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline"
          >
            <ArrowLeft className="size-4" /> Back to {member.display_name}
          </Link>
          {/* Printable as soon as ANY section landed. TWIN: the phones' "Share as text". */}
          <button
            type="button"
            onClick={() => window.print()}
            disabled={!shareable}
            className="inline-flex items-center gap-1.5 rounded-lg bg-primary px-3 py-1.5 text-sm font-semibold text-primary-foreground disabled:opacity-50"
          >
            <Printer className="size-4" /> Print card
          </button>
        </div>
        {card.includesPrivate && <p className="mt-2 text-sm text-muted-foreground">{EMERGENCY_PRIVATE_NOTE}</p>}
      </div>

      {/* The card itself — deliberately black-on-white with a red allergy band for legibility
          under any lighting, and self-contained so it prints as a wallet card. */}
      <div className="overflow-hidden rounded-xl border-2 border-black bg-white text-black">
        <div className="flex items-center justify-between border-b-2 border-black bg-black px-4 py-2 text-white">
          <span className="text-sm font-bold uppercase tracking-wide">Emergency Medical Card</span>
          <AlertTriangle className="size-5" aria-hidden />
        </div>
        <div className="flex flex-col gap-4 p-4 sm:flex-row">
          <div className="min-w-0 flex-1 space-y-3">
            <div>
              <p className="break-words text-lg font-bold leading-tight">{card.name}</p>
              <p className="text-sm">{card.identity}</p>
              {card.provenance.map((line) => <p key={line} className="text-sm font-semibold">{line}</p>)}
            </div>
            {card.sections.map((section) => {
              const danger = section.key === "allergies";
              return (
                <div key={section.key} className={danger ? "rounded-md bg-red-600/10 p-2 ring-1 ring-red-600/40" : undefined}>
                  <p className={`text-[11px] font-bold uppercase tracking-wide ${danger ? "text-red-700" : "text-black/70"}`}>
                    {section.title}
                  </p>
                  <div className="text-sm">
                    <EmergencySectionBody
                      section={section}
                      muted="text-black/70"
                      failed={
                        <p className="text-black/70">
                          {sectionReadError(section.subject)}{" "}
                          <button type="button" onClick={() => retry(section.key)} className="font-semibold underline print:hidden">
                            Try again
                          </button>
                        </p>
                      }
                    />
                  </div>
                </div>
              );
            })}
          </div>

          {qrSrc && (
            <div className="shrink-0 text-center">
              <img src={qrSrc} alt="Scannable emergency summary" width={152} height={152} className="mx-auto" />
              <p className="mt-1 text-xs text-black/70">Scan for this card as text (offline)</p>
            </div>
          )}
          {shareable && tooLong && (
            <p className="text-xs text-black/70 sm:w-32 sm:shrink-0">This card is too long for a scan code. Use the printed text.</p>
          )}
        </div>
        <p className="border-t border-black/20 px-4 py-1.5 text-xs text-black/70">{EMERGENCY_CAVEAT}</p>
      </div>
    </div>
  );
}
