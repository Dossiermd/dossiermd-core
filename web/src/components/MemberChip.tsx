import { Check, ChevronDown, Users } from "lucide-react";
import { MemberAvatar } from "@/components/MemberAvatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { SearchableSelect } from "@/components/ui/searchable-select";
import type { Member } from "@/lib/types";
import { cn } from "@/lib/utils";

// Rosters past these sizes change shape: the dropdown switcher becomes a searchable
// field, and the filter-chip row collapses behind a "+N more" menu. Big families are
// normal here (non-login relatives are ordinary members, seats default to unlimited).
const SEARCH_THRESHOLD = 12;
const CHIP_LIMIT = 10;

/** Living people first (otherwise stable) — deceased relatives stay pickable but stop
 *  crowding the top of every picker. */
export function livingFirst(members: Member[]): Member[] {
  return [...members].sort((a, b) => Number(a.is_deceased) - Number(b.is_deceased));
}

/** The person's avatar, or a group glyph for the "Everyone" entry (no id), whose initials would
 *  read as a person's. */
function ChipAvatar({ familyId, member, className }: { familyId: string; member: Member; className: string }) {
  if (!member.id) {
    return (
      <span aria-hidden="true" className={cn("inline-flex shrink-0 items-center justify-center rounded-full bg-accent text-primary", className)}>
        <Users className="size-3" />
      </span>
    );
  }
  return (
    <MemberAvatar
      familyId={familyId}
      memberId={member.id}
      name={member.display_name}
      hasPhoto={member.has_photo}
      photoScanStatus={member.photo_scan_status}
      className={className}
      decorative
    />
  );
}

/**
 * The design's member-picker "pill": a small avatar + the person's first name. With more than
 * one member it's a dropdown switcher (chevron); with one it's a static identity chip; past
 * SEARCH_THRESHOLD people it becomes a searchable field (typing beats scrolling). The one
 * shared control for picking the active person on a page header — replaces bare `<select>`s.
 */
export function MemberChip({
  familyId,
  members,
  value,
  onChange,
  className,
}: {
  familyId: string;
  members: Member[];
  value: string;
  onChange: (id: string) => void;
  className?: string;
}) {
  const active = members.find((m) => m.id === value) ?? members[0];
  if (!active) return null;
  const sorted = livingFirst(members);
  if (members.length > SEARCH_THRESHOLD) {
    return (
      <SearchableSelect
        aria-label="Switch person"
        className={cn("w-52", className)}
        value={active.id}
        onChange={onChange}
        options={sorted.map((m) => ({
          value: m.id,
          label: m.is_deceased ? `${m.display_name} (deceased)` : m.display_name,
        }))}
      />
    );
  }
  const inner = (
    <>
      <ChipAvatar familyId={familyId} member={active} className="size-[22px] text-[9px]" />
      <span className="max-w-[8rem] truncate">{active.display_name.split(" ")[0]}</span>
    </>
  );
  const base = cn(
    "flex items-center gap-2 rounded-full border border-border bg-card py-1 pl-1 pr-3 text-[12px] font-semibold",
    className,
  );
  if (members.length <= 1) return <span className={base}>{inner}</span>;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button className={cn(base, "transition-colors hover:bg-accent")} aria-label="Switch person">
          {inner}
          <ChevronDown className="size-4 text-ink-3" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {sorted.map((m) => (
          <DropdownMenuItem key={m.id} onSelect={() => onChange(m.id)}>
            <ChipAvatar familyId={familyId} member={m} className="size-5 text-[8px]" />
            {m.display_name}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** One pill chip — shared by the "Everyone" chip, the member chips, and the "+N more"
 *  trigger so the row can't drift out of style with itself. */
function chipCls(active: boolean): string {
  return cn(
    "inline-flex items-center gap-1.5 rounded-full border py-1 pl-1 pr-3 text-[12px] font-semibold transition-colors",
    active
      ? "border-primary/30 bg-accent text-primary"
      : "border-border bg-card text-muted-foreground hover:text-foreground",
  );
}

/**
 * A ROW of person filter chips (the design's scoped-by-person selector): one rounded-full pill
 * per member — avatar + first name; the active one fills with the teal/sage tint, turns teal,
 * and gains a trailing check. The single-select counterpart to MemberChip's dropdown, for
 * pages that filter their content by person. Renders nothing for a one-person family. Past
 * CHIP_LIMIT people the tail collapses behind a "+N more" menu (the active person is always
 * a visible chip — picking from the menu swaps them in).
 */
export function MemberFilterChips({
  familyId,
  members,
  value,
  onChange,
  className,
  allLabel,
}: {
  familyId: string;
  members: Member[];
  value: string;
  onChange: (id: string) => void;
  className?: string;
  /** When set, a leading chip with this label selects "" (no member filter) — turning
   *  the chips into an Everyone-vs-one-person filter (e.g. Reminders "mine vs everyone"). */
  allLabel?: string;
}) {
  if (members.length <= 1) return null;
  const sorted = livingFirst(members);
  let visible = sorted;
  let overflow: Member[] = [];
  if (sorted.length > CHIP_LIMIT) {
    visible = sorted.slice(0, CHIP_LIMIT);
    overflow = sorted.slice(CHIP_LIMIT);
    const selected = overflow.find((m) => m.id === value);
    if (selected) {
      // The active person is always a visible chip — swap them in for the last slot.
      const displaced = visible[visible.length - 1];
      visible = [...visible.slice(0, -1), selected];
      overflow = [displaced, ...overflow.filter((m) => m.id !== value)];
    }
  }
  return (
    <div className={cn("flex flex-wrap gap-2", className)}>
      {allLabel && (
        <button
          type="button"
          aria-pressed={value === ""}
          onClick={() => onChange("")}
          className={cn(chipCls(value === ""), "px-3")}
        >
          {allLabel}
          {value === "" && <Check className="size-3.5" />}
        </button>
      )}
      {visible.map((m) => {
        const active = m.id === value;
        return (
          <button
            key={m.id}
            type="button"
            aria-pressed={active}
            // The chip shows only the first name, which two people may share.
            aria-label={m.display_name}
            onClick={() => onChange(m.id)}
            className={chipCls(active)}
          >
            <MemberAvatar
              familyId={familyId}
              memberId={m.id}
              name={m.display_name}
              hasPhoto={m.has_photo}
              photoScanStatus={m.photo_scan_status}
              className="size-[22px] text-[9px]"
              decorative
            />
            {m.display_name.split(" ")[0]}
            {active && <Check className="size-3.5" />}
          </button>
        );
      })}
      {overflow.length > 0 && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              aria-label={`Show ${overflow.length} more people`}
              className={cn(chipCls(false), "px-3")}
            >
              +{overflow.length} more
              <ChevronDown className="size-3.5" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {overflow.map((m) => (
              <DropdownMenuItem key={m.id} onSelect={() => onChange(m.id)}>
                <MemberAvatar
                  familyId={familyId}
                  memberId={m.id}
                  name={m.display_name}
                  hasPhoto={m.has_photo}
                  photoScanStatus={m.photo_scan_status}
                  className="size-5 text-[8px]"
                  decorative
                />
                {m.display_name}
                {m.is_deceased && (
                  <span className="text-xs text-muted-foreground">(deceased)</span>
                )}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  );
}
