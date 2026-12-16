import type { ComponentType, ReactNode } from "react";
import { FileStack, FlaskConical, Inbox, Pill, Target, UserPlus, Users, Watch } from "lucide-react";
import type { FollowUpKey } from "@/lib/onboardingGoals";
import type { Member } from "@/lib/types";
import { DeviceStep } from "./DeviceStep";
import { EmailInStep } from "./EmailInStep";
import { InviteStep } from "./InviteStep";
import { LabStep } from "./LabStep";
import { MedicationStep } from "./MedicationStep";
import { MoreDocumentsStep } from "./MoreDocumentsStep";
import { RelativesStep } from "./RelativesStep";
import { TargetsStep } from "./TargetsStep";

/** Every follow-up step is an inline form for the signed-in user's own profile. */
export interface FollowUpProps {
  familyId: string;
  self: Member;
  onDone: () => void;
}

/** Cheap "is this already set up?" facts a step may read to show its done state (none yet). */
export type FollowUpProbes = Record<string, unknown>;

export interface FollowUpDef {
  title: string;
  description: string;
  icon: ReactNode;
  Form: ComponentType<FollowUpProps>;
  /** Optional done-state probe; unused until the steps add their probes. */
  done?: (probes: FollowUpProbes) => boolean;
}

/** The follow-up step registry, keyed like `FollowUpKey` (`lib/onboardingGoals.ts`). Each step's
 *  form lives in its own file beside this one. */
export const FOLLOW_UP_STEPS: Record<FollowUpKey, FollowUpDef> = {
  medication: {
    title: "Add a medication",
    description: "Add its name and how often you take it.",
    icon: <Pill />,
    Form: MedicationStep,
  },
  lab: {
    title: "Add a lab result",
    description: "Type in one result from a recent test. You can add the full report later.",
    icon: <FlaskConical />,
    Form: LabStep,
  },
  relatives: {
    title: "Add your close relatives",
    description: "Parents and siblings help show health patterns that run in a family.",
    icon: <Users />,
    Form: RelativesStep,
  },
  invite: {
    title: "Invite someone to join",
    description: "Give a partner or relative their own login to this space.",
    icon: <UserPlus />,
    Form: InviteStep,
  },
  moreDocuments: {
    title: "Upload more documents",
    description: "Letters, results and scans stay together, encrypted before they're stored.",
    icon: <FileStack />,
    Form: MoreDocumentsStep,
  },
  emailIn: {
    title: "Set up your email-in address",
    description: "Forward letters and results to a private address and they arrive in your inbox here.",
    icon: <Inbox />,
    Form: EmailInStep,
  },
  device: {
    title: "Connect a device",
    description: "Bring in readings from a watch, a scale or a health app.",
    icon: <Watch />,
    Form: DeviceStep,
  },
  targets: {
    title: "Set your targets",
    description: "Pick daily goals for steps, sleep, calories and weight. All optional.",
    icon: <Target />,
    Form: TargetsStep,
  },
};
