import { useId } from "react";
import { Field } from "@/components/ui/label";
import { Select } from "@/components/ui/input";
import { noOwnerWarning } from "@/lib/erasure";
import type { Schemas } from "@/lib/schema";
import { pendingMembershipRole, roleLabel } from "@/lib/roles";

/** What the OLD family keeps when a member moves out — mirrors `MoveOutRequest.retention`. */
export type Retention = Schemas["MoveOutRequest"]["retention"];

const RETENTION_OPTIONS: { value: Retention; label: string; hint: string }[] = [
  {
    value: "full_copy",
    label: "Full copy",
    hint: "This family keeps everything recorded here, as well as a copy moving with them.",
  },
  {
    value: "placeholder",
    label: "Basic profile only",
    hint: "This family keeps their name, photo and relationships; their medical data moves with them.",
  },
  {
    value: "placeholder_hereditary",
    label: "Basic profile + hereditary conditions",
    hint: "Same as above, but conditions flagged hereditary stay so family history keeps working.",
  },
];

/**
 * The canonical "what stays" radio group. Move-out/graduation keep their three options
 * and copy; leave/closure supply STAYS_OPTIONS without the move-specific disclosures.
 */
export function RetentionChooser<T extends string = Retention>({
  value,
  onChange,
  options,
  handover = false,
  disabled = false,
}: {
  value: T;
  onChange: (v: T) => void;
  options?: readonly { value: T; label: string; hint?: string }[];
  /** A handover by link, which can't carry anything private: no journal moves with it. */
  handover?: boolean;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <fieldset className="space-y-2" disabled={disabled}>
      <legend className="text-sm font-medium">What stays in this family?</legend>
      <div className="space-y-1.5" role="radiogroup" aria-label="What stays in this family?">
        {(options ?? RETENTION_OPTIONS).map((opt, index) => (
          <label key={opt.value} className="flex cursor-pointer items-start gap-2 text-sm">
            <input
              type="radio"
              id={`${id}-${index}`}
              name={id}
              className="mt-1"
              checked={value === opt.value}
              disabled={disabled}
              onChange={() => onChange(opt.value as T)}
            />
            <span>
              <span className="font-medium">{opt.label}</span>{" "}
              {opt.hint && <span className="text-muted-foreground">— {opt.hint}</span>}
            </span>
          </label>
        ))}
      </div>
      {/* True whatever is chosen above: the journal travels with the person and any entries
          left here are sealed — "Full copy" must not read as "this family keeps
          their diary". */}
      {!options && (
        <p className="text-sm text-muted-foreground">
          {handover
            ? "A link can't move a journal or anything else kept private. If there is any, no link is made and you'll see why."
            : "Their journal always moves with them and stays private to them — this family can't open it afterwards."}
        </p>
      )}
      {!options && value !== "full_copy" && (
        <p className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">
          Medical data recorded here will be removed from this family — their copy moves with
          them.
        </p>
      )}
    </fieldset>
  );
}

/** Beside "what stays" in leave and account closure, where the picker would otherwise be. */
export function NoOwnerWarning({ family }: { family: string }) {
  return (
    <p className="rounded-md border border-ochre/40 bg-ochre-tint p-3 text-sm font-medium">
      {noOwnerWarning(family)}
    </p>
  );
}

/** The same successor picker is used by leave and account closure.
 *  Inline candidate label + pending-role help copy ↔ Android ui/StaysChooser.kt newOwnerLabel
 *  ↔ iOS UI/StaysChooser.swift newOwnerLabel. */
export function NewOwnerPicker({
  candidates,
  value,
  onChange,
  disabled = false,
}: {
  candidates: Schemas["OwnerCandidate"][];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Field label="New owner" htmlFor={id} hint="Choose someone to own the family after you leave.">
        <Select
          id={id}
          required
          value={value}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
        >
          <option value="">Choose a new owner</option>
          {candidates.map((candidate) => (
            <option key={candidate.user_id} value={candidate.user_id}>
              {candidate.display_name}{pendingMembershipRole(candidate.pending_role)
                ? ` (invited as ${roleLabel(candidate.pending_role!)}, not confirmed yet)` : ""}
            </option>
          ))}
        </Select>
      </Field>
      {candidates.some((c) => pendingMembershipRole(c.pending_role)) && (
        <p className="text-xs text-muted-foreground">Choosing someone whose role is still waiting makes them an owner.</p>
      )}
    </div>
  );
}
