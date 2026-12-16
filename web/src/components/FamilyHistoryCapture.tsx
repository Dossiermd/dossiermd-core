import { UserPlus } from "lucide-react";
import { useRef, useState } from "react";
import { AddMemberDialog } from "@/components/AddMemberDialog";
import { AddRecordDialog } from "@/components/AddRecordDialog";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import type { Member } from "@/lib/types";

/** Exact copy, shared with Android `ui/FamilyHistoryCapture.kt` ↔ iOS
 *  `Screens/FamilyHistoryCapture.swift`. */
export const CAPTURE_COPY = {
  action: "Add a relative",
  saveRelative: "Save relative",
  conditionFailed: "Relative saved. The condition wasn't saved. Try again.",
} as const;

/**
 * Family-history capture: two explicit saves through the canonical editors — the
 * person (AddMemberDialog, related to the subject in ONE request) and then their hereditary
 * condition (AddRecordDialog, "Relevant to blood relatives" on). Each keeps its own write and
 * idempotency key; the saved relative is frozen while the condition is retried, and closing at
 * any point never deletes them. The global selection is never changed.
 */
export function FamilyHistoryCapture({
  familyId,
  subject,
  members,
  onChanged,
  onClose,
}: {
  familyId: string;
  subject: Member;
  members: Member[];
  onChanged?: () => void;
  onClose?: () => void;
}) {
  const [stage, setStage] = useState<"idle" | "relative" | "condition">("idle");
  const [saved, setSaved] = useState<Member | null>(null);
  // The member dialog reports "closed" right after "created"; the ref tells the two apart.
  const savedRef = useRef<Member | null>(null);
  const finish = () => {
    savedRef.current = null;
    setSaved(null);
    setStage("idle");
    onClose?.();
  };
  return (
    <>
      <WriteGate>
        <Button variant="outline" size="sm" onClick={() => setStage("relative")}>
          <UserPlus /> {CAPTURE_COPY.action}
        </Button>
      </WriteGate>
      <AddMemberDialog
        familyId={familyId}
        members={members}
        hideTrigger
        open={stage === "relative"}
        onOpenChange={(open) => {
          if (!open && !savedRef.current) finish();
        }}
        defaultAnchorId={subject.id}
        title={CAPTURE_COPY.action}
        submitLabel={CAPTURE_COPY.saveRelative}
        onCreated={(member) => {
          savedRef.current = member;
          setSaved(member);
          setStage("condition");
          onChanged?.();
        }}
      />
      {saved && (
        <AddRecordDialog
          familyId={familyId}
          member={saved}
          allowedTypes={["condition"]}
          hideTrigger
          open={stage === "condition"}
          onOpenChange={(open) => {
            if (!open) finish();
          }}
          title={`Add a condition for ${saved.display_name}`}
          defaultHereditary
          failureNote={CAPTURE_COPY.conditionFailed}
          onCreated={() => onChanged?.()}
        />
      )}
    </>
  );
}
