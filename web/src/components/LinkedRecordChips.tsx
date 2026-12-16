import { linkedRecordOptions } from "@/lib/documentLinks";
import type { MedicalRecord, Member } from "@/lib/types";

/**
 * THE linked-record chips of a document or study page: only the target person's
 * records, disambiguated like the condition chips, each opening that record's canonical
 * detail. Read for every role.
 */
export function LinkedRecordChips({
  records,
  linkedIds,
  member,
  memberId,
  onOpen,
}: {
  records: readonly MedicalRecord[];
  linkedIds: readonly string[];
  member: Pick<Member, "id" | "display_name"> | undefined;
  memberId: string;
  onOpen: (record: MedicalRecord) => void;
}) {
  const chips = linkedRecordOptions(records, linkedIds, member, memberId);
  if (chips.length === 0) return null;
  return (
    <span role="group" aria-label="Linked records" className="flex flex-wrap justify-end gap-1.5">
      {chips.map(({ record, label }) => (
        <button
          key={record.id}
          type="button"
          onClick={() => onOpen(record)}
          className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-semibold text-foreground hover:text-primary"
        >
          {label}
        </button>
      ))}
    </span>
  );
}
