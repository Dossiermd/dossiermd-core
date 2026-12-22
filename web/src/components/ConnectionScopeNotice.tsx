import { Info } from "lucide-react";
import { cn } from "@/lib/utils";

export type ConnectionScopeStage = "connect" | "link";

/** The frozen disclosure text for a stage (`otherFamilyName` fills every "X"; falls back
 *  to "their family"). Render it through `ConnectionScopeNotice` — see the rules there. */
export function connectionScopeText(
  stage: ConnectionScopeStage,
  otherFamilyName?: string | null,
): string {
  if (stage === "connect") {
    return (
      "Connecting shares no health records. Once the request is accepted, owners and admins in " +
      "each family can see the other family's list of people — names, sex, birth year, whether " +
      "they have died, and who holds the account — so relatives can be matched. Either family " +
      "can disconnect later, but what has already been seen can't be taken back."
    );
  }
  const x = otherFamilyName ?? "their family";
  return (
    `While your families are linked, your family tree shows everyone in ${x} — names, sex, ` +
    `birth year, whether they've died and how they're related — and everyone with access to ` +
    `${x} sees everyone in yours. From families linked only through them, you see just the ` +
    `close blood relatives of people in your family, and families that ${x} is linked with, ` +
    `now or later, see the people in yours who are their close blood relatives. After linking, ` +
    `a condition recorded for someone can be shared automatically with a linked family that ` +
    `holds a blood relative of theirs. By default this covers only hereditary conditions and ` +
    `only a parent, child or sibling; the recording family's sharing settings can turn it off, ` +
    `or extend it to more distant relatives and to other records. Records marked private are ` +
    `never shared.`
  );
}

/**
 * The canonical data-scope disclosure for connecting families
 * — one concept, one component. Shown BEFORE sending a connection request and before
 * accepting one ("connect"), and before proposing/confirming an identity link, on a
 * graduation accept that keeps the families linked, and under the move-out/graduate
 * "keep connected" toggles ("link"). The link text starts "While your families are linked"
 * so it is also true where the link is made automatically.
 *
 * TWIN: Android ui/ConnectionScope.kt ↔ iOS UI/ConnectionScope.swift, pinned by
 * tests/fixtures/connection_scope_v1.json.
 *
 * Keep the text in step with what the server actually exposes — never soften or broaden it:
 * the roster (who's in the other family) is owner/admin-only (`app/api/links.py
 * list_candidate_members`), and the connected tree shows direct-link households whole but
 * farther households only as close blood relatives, in BOTH directions
 * (`app/services/family_tree.py visible_logical_ids`).
 */
export function ConnectionScopeNotice({
  stage,
  otherFamilyName,
  className,
}: {
  stage: ConnectionScopeStage;
  otherFamilyName?: string | null;
  className?: string;
}) {
  return (
    <div role="note" className={cn("flex gap-2.5 rounded-xl bg-muted px-4 py-3", className)}>
      <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
      <p className="text-[12px] font-medium leading-relaxed text-muted-foreground">
        {connectionScopeText(stage, otherFamilyName)}
      </p>
    </div>
  );
}
