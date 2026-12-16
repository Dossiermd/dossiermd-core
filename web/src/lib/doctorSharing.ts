/**
 * Copy for the one "Share with a doctor" flow (Person → Sections → Review → Share) and
 * the four access distinctions on Sharing, Reports, Users and the sharing help. Byte-identical
 * with tests/fixtures/doctor_sharing_v1.json. Review copy stays in lib/reportReview.ts.
 * TWIN: Android ui/DoctorSharingFlow.kt DoctorSharingCopy/ACCESS_KINDS ↔ iOS
 * UI/DoctorSharingFlow.swift DoctorSharingCopy/ACCESS_KINDS.
 */
export const DOCTOR_SHARING_COPY = {
  ENTRY: "Share with a doctor",
  STEP_PERSON: "Person",
  STEP_SECTIONS: "Sections",
  STEP_REVIEW: "Review",
  STEP_SHARE: "Share",
  PERSON_LABEL: "Person",
  PERSON_PLACEHOLDER: "Choose a person",
  PERSON_REQUIRED: "Choose who this report is about.",
  NO_PERSON: "Add a person to your family before sharing a report.",
  CONTINUE: "Continue",
  BACK: "Back",
  CONTINUE_TO_DELIVERY: "Continue to delivery",
  DELIVERY_HEADING: "How do you want to share it?",
  DELIVERY_LINK: "Protected link",
  DELIVERY_PRINT: "Print / PDF",
  DELIVERY_EMAIL: "Email a care-team contact",
  CREATE_LINK: "Create protected link",
  SEND_LINK: "Send protected link",
  PRINT_ACTION: "Print / Save PDF",
  EMAIL_LINK_ONLY: "We email the link only. Send the password separately.",
  EMAIL_UNCONFIRMED: "Link created. Email delivery is unconfirmed; copy the link to share it.",
  MINT_UNCONFIRMED: "We couldn't confirm whether the link was created. Refresh the active links to check before you try again.",
  REFRESH_LINKS: "Refresh links",
  SUMMARY_HEADING: "Before you share",
  SUMMARY_SEND_TO: "Send to",
  SUMMARY_PERSON: "Person",
  SUMMARY_EXPIRES: "Expires",
  SUMMARY_PROTECTION: "Protection",
  PROTECTION_PASSWORD: "A password is needed to open it.",
  PROTECTION_NONE: "No password: anyone holding the link can open it.",
  PRINT_SCOPE_UNSUPPORTED: "Printing this selection is not available here yet. Your selection has been kept.",
  INVENTORY_HEADING: "Logins and invitations",
} as const;

export interface AccessKind {
  key: "reports" | "connections" | "logins" | "schedules";
  label: string;
  copy: string;
}

export const ACCESS_KINDS: readonly AccessKind[] = [
  { key: "reports", label: "Reports", copy: "Choose parts of one person’s record to show a doctor, as a protected link or a printed copy." },
  { key: "connections", label: "Connections", copy: "Connect separate family accounts to share the records and family-history details you choose." },
  { key: "logins", label: "Users and logins", copy: "Give someone their own sign-in to this family’s records, with the role you choose." },
  { key: "schedules", label: "Scheduled reports", copy: "Send a fresh protected report link automatically; each link remains active until it expires or you revoke it." },
];
