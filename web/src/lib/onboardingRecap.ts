// The setup wizard's recap model: what was saved during this run, grouped by kind.
// Pure — no I/O. Web-only for now; the native twins keep the same list in their wizard state.

export type RecapKind =
  | "person"
  | "record"
  | "measurement"
  | "document"
  | "medication"
  | "lab"
  | "relative"
  | "invite"
  | "emailIn"
  | "device"
  | "target";

export interface RecapItem {
  kind: RecapKind;
  id?: string;
  label: string;
  href: string;
}

/** A neutral label for an item whose real one (which can carry a health value) was not kept. */
export function genericRecapLabel(kind: RecapKind): string {
  return GENERIC_LABELS[kind];
}

const GENERIC_LABELS: Record<RecapKind, string> = {
  person: "Person",
  record: "Condition",
  measurement: "Reading",
  document: "Document",
  medication: "Medication",
  lab: "Lab result",
  relative: "Relative",
  invite: "Invitation",
  emailIn: "Email-in address",
  device: "Device",
  target: "Target",
};

/** Group order and plain-language group titles. */
const GROUPS: { kind: RecapKind; title: string }[] = [
  { kind: "person", title: "People" },
  { kind: "record", title: "Health records" },
  { kind: "measurement", title: "Measurements" },
  { kind: "document", title: "Documents" },
  { kind: "medication", title: "Medications" },
  { kind: "lab", title: "Lab results" },
  { kind: "relative", title: "Relatives" },
  { kind: "invite", title: "Invitations" },
  { kind: "emailIn", title: "Email-in address" },
  { kind: "device", title: "Connected devices" },
  { kind: "target", title: "Targets" },
];

/** Items grouped by kind in the fixed group order; kinds with no items are left out. */
export function recapGroups(items: RecapItem[]): { title: string; items: RecapItem[] }[] {
  return GROUPS.map((g) => ({ title: g.title, items: items.filter((i) => i.kind === g.kind) })).filter(
    (g) => g.items.length > 0,
  );
}
