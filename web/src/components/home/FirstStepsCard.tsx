import { useQuery } from "@tanstack/react-query";
import { Activity, ChevronRight, FileText, FlaskConical, Pill, Users, Watch } from "lucide-react";
import type { ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { HomeCard } from "@/components/home/HomeCard";
import { useQuickActions, type QuickAction } from "@/components/QuickActions";
import { IconTile } from "@/components/ui/section";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useUnitCapabilities } from "@/lib/capabilities";
import { useFeatureFlagState } from "@/lib/featureFlags";
import { useMarkOnboarding } from "@/lib/onboarding";
import { FIRST_STEP_COPY, firstStepKeys, FIRST_STEPS_KEY, type FirstStepKey } from "@/lib/onboardingGoals";
import { hasPrivateOmitted } from "@/lib/privateOmitted";
import { useUnitRole } from "@/lib/roles";
import type { Member } from "@/lib/types";
import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useAuth } from "@/providers/AuthProvider";

// TWIN: Android ui/FirstSteps.kt ↔ iOS Screens/FirstStepsCard.swift.

const ICONS: Record<FirstStepKey, ReactNode> = {
  medication: <Pill />,
  lab: <FlaskConical />,
  person: <Users />,
  document: <FileText />,
  device: <Watch />,
  reading: <Activity />,
};

/** The steps that are one of the header's quick actions; the other two open their own page. */
const ACTIONS: Partial<Record<FirstStepKey, QuickAction>> = {
  medication: "medication", person: "person", document: "document", reading: "measurement",
};

/** Sources a person types in themselves; anything else came from a device or a file. */
const TYPED = ["manual", "home_test", "voice"];

/**
 * The things to try first, from the goals picked in setup. A step leaves the list once the account
 * holds one, and the card goes with the last. Nothing shows until every read has answered: a failed
 * read is not "none". Mount it only while setup's list is wanted, so nobody else pays for the reads.
 */
export function FirstStepsCard({ familyId, selfId, members }: { familyId: string; selfId: string; members: Member[] }) {
  const { user } = useAuth();
  const { canManage } = useUnitRole();
  const { soloMembers } = useUnitCapabilities();
  const { flag, raw } = useFeatureFlagState();
  const openAction = useQuickActions();
  const navigate = useNavigate();
  const mark = useMarkOnboarding();

  const medications = useFeatureQuery(["medications"], {
    queryKey: ["supplements", familyId, "setup-probe"],
    queryFn: ({ signal }) => api.listSupplements(familyId, { kind: "medication", include_inactive: true }, signal),
  });
  const labs = useFeatureQuery(["labs"], {
    queryKey: ["lab-panels", familyId, "setup-probe"],
    queryFn: ({ signal }) => api.listLabPanels(familyId, undefined, { limit: 1, signal }),
  });
  const documents = useFeatureQuery(["documents"], {
    queryKey: ["documents", familyId, { ungrouped: true }],
    queryFn: ({ signal }) => api.listDocuments(familyId, { ungrouped: true }, signal),
  });
  const collections = useFeatureQuery(["documents"], {
    queryKey: ["collections", familyId],
    queryFn: ({ signal }) => api.listCollections(familyId, undefined, signal),
  });
  const readings = useQuery({
    queryKey: ["measurements", familyId, "first-steps"],
    queryFn: () => api.listMeasurements(familyId, { limit: 50 }),
  });

  const on = { medications: flag("medications"), labs: flag("labs"), documents: flag("documents") };
  const answered = raw !== undefined && readings.isSuccess
    && (!on.medications || medications.isSuccess) && (!on.labs || labs.isSuccess)
    && (!on.documents || (documents.isSuccess && collections.isSuccess));
  if (!answered) return null;

  // A private entry this device can't open still counts as one the account holds.
  const done: Record<FirstStepKey, boolean> = {
    medication: !!medications.data?.length || hasPrivateOmitted(["supplements"], null, familyId),
    lab: !!labs.data?.items.length || hasPrivateOmitted(["lab-panels"], null, familyId),
    person: members.length > 1,
    document: !!documents.data?.length || !!collections.data?.length
      || hasPrivateOmitted(["documents", "collections"], null, familyId),
    device: readings.data.some((r) => r.source_id && !TYPED.includes(r.source)),
    reading: readings.data.length > 0,
  };
  const steps = firstStepKeys(user?.goals, {
    canManage, soloMembers, medicationsEnabled: on.medications, labsEnabled: on.labs, documentsEnabled: on.documents,
  });
  const open = steps.filter((key) => !done[key]);
  if (open.length === 0) return null;

  const start = (key: FirstStepKey) => {
    const action = ACTIONS[key];
    if (action) openAction(action);
    else navigate(key === "lab" ? `/labs/${selfId}?do=add-lab` : "/integrations");
  };
  return (
    <HomeCard title="Good first steps" meta={`${steps.length - open.length} of ${steps.length} done`}>
      <p className="text-[14px] text-muted-foreground">Picked from what you told us. Do them in any order.</p>
      <ul className="mt-2 grid gap-x-4 md:grid-cols-2">
        {open.map((key) => (
          <li key={key}>
            <button type="button" onClick={() => start(key)}
              className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left hover:bg-muted/50">
              <IconTile tone="teal" size={42} className="rounded-[13px] [&_svg]:size-[19px]">{ICONS[key]}</IconTile>
              <span className="min-w-0 flex-1">
                <span className="block text-[14px] font-semibold">{FIRST_STEP_COPY[key].title}</span>
                <span className="block text-[12.5px] leading-snug text-muted-foreground">{FIRST_STEP_COPY[key].blurb}</span>
              </span>
              <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
            </button>
          </li>
        ))}
      </ul>
      <Button variant="ghost" size="sm" className="mt-2" onClick={() => void mark(FIRST_STEPS_KEY, "skipped")}>
        Hide this list
      </Button>
    </HomeCard>
  );
}
