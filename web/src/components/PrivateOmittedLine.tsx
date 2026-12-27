import { Lock } from "lucide-react";
import { useLocation } from "react-router-dom";
import { HEREDITARY_RECORDS, PRIVATE_OMITTED_MESSAGE, usePrivateOmitted } from "@/lib/privateOmitted";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useUnit } from "@/providers/UnitProvider";

const EVERYTHING = [
  "records", "documents", "collections", "lab-panels", "lab-results", "supplements", "supplement-intakes",
  "events", "cycle-logs", "pregnancies", "treatment-cycles", "genetic-variants", "hubs", "hereditary-risk",
];

interface PageReads {
  /** The lists a page shows that can hold private entries. */
  resources: string[];
  /** The page shows the whole family, or reads it whole and picks one person's entries out. */
  family?: boolean;
}

/** The signed-in pages, by the first part of their address. A page that is on neither list fails
 *  `PrivateOmittedLine.test.tsx`. */
export const PAGES_WITH_PRIVATE_ENTRIES: Record<string, PageReads> = {
  "": { resources: ["records", "supplements", "supplement-intakes", "events", "lab-panels", "documents"], family: true },
  people: { resources: EVERYTHING },
  "family-history": { resources: ["hereditary-risk"] },
  caregiver: { resources: ["overview"], family: true },
  calendar: { resources: ["events"], family: true },
  reminders: { resources: ["events"], family: true },
  log: { resources: ["events"], family: true },
  measurements: { resources: ["supplements", "supplement-intakes"] },
  sleep: { resources: ["supplements", "supplement-intakes", "events"] },
  journal: { resources: ["records", "events"] },
  screening: { resources: ["events", "hereditary-risk"] },
  exercise: { resources: ["events"] },
  assessments: { resources: ["events"] },
  nutrition: { resources: ["supplements"] },
  hubs: { resources: ["hubs"] },
  condition: { resources: ["records", "hubs"], family: true },
  pedigree: { resources: [HEREDITARY_RECORDS], family: true },
  treatments: { resources: ["treatment-cycles"] },
  genetics: { resources: ["genetic-variants"] },
  "care-team": { resources: ["records"], family: true },
  allergies: { resources: ["records"], family: true },
  "year-review": { resources: ["events", "supplements"] },
  cycle: { resources: ["cycle-logs", "events", "pregnancies"] },
  intimacy: { resources: ["cycle-logs"] },
  pregnancy: { resources: ["pregnancies", "cycle-logs", "events"] },
  history: { resources: ["records", "events", "lab-panels", "documents", "collections"] },
  labs: { resources: ["lab-panels", "lab-results"] },
  supplements: { resources: ["supplements", "supplement-intakes"] },
  medications: { resources: ["supplements", "supplement-intakes"] },
  documents: { resources: ["documents", "collections", "records"], family: true },
  collections: { resources: ["collections", "records"], family: true },
  notifications: { resources: ["notifications"], family: true },
};

/** One quiet line: this page left private entries out. Never dismissible, because a page that
 *  looks whole could hide a medicine. TWIN: Android `PrivateOmittedLine` (ui/PrivateOmitted.kt)
 *  ↔ iOS `PrivateOmittedLine` (UI/PrivateOmitted.swift). */
export function PrivateOmittedLine({ resources, memberId, familyId }: {
  resources: string[];
  memberId?: string | null;
  familyId?: string;
}) {
  if (!usePrivateOmitted(resources, memberId, familyId)) return null;
  return (
    <p role="status" className="mb-4 flex items-center gap-2 text-sm text-muted-foreground">
      <Lock className="size-4 shrink-0" aria-hidden />
      {PRIVATE_OMITTED_MESSAGE}
    </p>
  );
}

/** The line for the page at the current address, mounted once in the app shell. */
export function PagePrivateOmittedLine() {
  const { pathname } = useLocation();
  const { members, activeMemberId } = useActiveMember();
  const { activeUnit } = useUnit();
  // A condition page made from a template has colons in its id, which links escape.
  const [page = "", id] = pathname.replace(/%3A/gi, ":").split("/").filter(Boolean);
  const reads = PAGES_WITH_PRIVATE_ENTRIES[page];
  if (!reads) return null;
  const memberId = reads.family ? null : members.some((m) => m.id === id) ? id : activeMemberId;
  const resources = page === "hubs" && id ? [`hub-data/${id}`] : reads.resources;
  return <PrivateOmittedLine resources={resources} memberId={page === "hubs" && id ? null : memberId} familyId={activeUnit?.id} />;
}
