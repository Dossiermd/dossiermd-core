import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import type { Member } from "@/lib/types";

/**
 * The canonical person picker for a create flow opened from outside a person's page (quick
 * add's reading and dose dialogs): a labelled select of the family's people. The caller
 * defaults `value` to the header's active person, so the dialog never silently logs for
 * someone other than the person the page on screen is showing.
 */
export function MemberSelect({
  members,
  value,
  onChange,
  id,
  label = "Person",
  placeholder,
}: {
  members: Member[];
  value: string;
  onChange: (memberId: string) => void;
  id: string;
  label?: string;
  placeholder?: string;
}) {
  const ordered = [...members].sort((a, b) => (a.is_deceased ? 1 : 0) - (b.is_deceased ? 1 : 0));
  return (
    <Field label={label} htmlFor={id}>
      <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        {placeholder && !value && (
          <option value="" disabled>
            {placeholder}
          </option>
        )}
        {ordered.map((m) => (
          <option key={m.id} value={m.id}>
            {m.display_name}
            {m.is_deceased ? " (deceased)" : ""}
          </option>
        ))}
      </Select>
    </Field>
  );
}
