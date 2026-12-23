import { Check } from "lucide-react";
import { useRef } from "react";
import { cn } from "@/lib/utils";

/**
 * The canonical **full-width single-choice list** — one question, one answer, stacked rows.
 *
 * Distinct from `ChoiceChipGroup` (pills, always has a value, used for filters and small
 * enums): this is for questionnaire items, where the option labels are sentences, the list
 * starts UNANSWERED, and there may be a dozen of them on one screen.
 *
 * It exists because the take-a-questionnaire form used to hand-roll `role="radiogroup"` /
 * `role="radio"` and implement none of the keyboard contract those roles promise: arrow keys
 * did nothing and every option was its own tab stop (36 of them for PHQ-9, 60 for PHQ-15).
 *
 *
 * Behaviour it guarantees:
 *  - the group is ONE tab stop — the selected option, or the FIRST option while unanswered
 *    (a roving group with no value would otherwise be unreachable by Tab entirely);
 *  - Arrow keys select AND move focus, wrapping; Home/End jump to the ends;
 *  - selection shows a check glyph as well as colour (WCAG 1.4.1 + high-contrast mode);
 *  - the option's numeric scoring weight is NOT rendered — see the band table instead.
 */
export function OptionRadioGroup<T extends string | number>({
  label,
  labelledBy,
  options,
  value,
  onChange,
  disabled = false,
  className,
}: {
  /** Accessible name for the group. Omit when `labelledBy` points at a visible legend. */
  label?: string;
  labelledBy?: string;
  options: { label: string; value: T }[];
  value: T | undefined;
  onChange: (next: T) => void;
  disabled?: boolean;
  className?: string;
}) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const selectedIndex = options.findIndex((o) => o.value === value);
  // While unanswered the first option carries the tab stop, so the group is reachable.
  const tabStop = selectedIndex === -1 ? 0 : selectedIndex;

  const moveTo = (index: number) => {
    const next = options[(index + options.length) % options.length];
    if (!next) return;
    onChange(next.value);
    // Focus follows selection — otherwise the tab stop silently moves away from where the
    // user is looking, and the next Tab jumps somewhere unexpected.
    refs.current[(index + options.length) % options.length]?.focus();
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    // With nothing selected, arrowing starts at the first option rather than the second.
    const from = selectedIndex === -1 ? -1 : selectedIndex;
    switch (e.key) {
      case "ArrowDown":
      case "ArrowRight":
        e.preventDefault();
        moveTo(from + 1);
        break;
      case "ArrowUp":
      case "ArrowLeft":
        e.preventDefault();
        moveTo(from === -1 ? options.length - 1 : from - 1);
        break;
      case "Home":
        e.preventDefault();
        moveTo(0);
        break;
      case "End":
        e.preventDefault();
        moveTo(options.length - 1);
        break;
    }
  };

  return (
    <div
      role="radiogroup"
      aria-label={label}
      aria-labelledby={labelledBy}
      className={cn("grid gap-1.5", className)}
    >
      {options.map((o, i) => {
        const selected = i === selectedIndex;
        return (
          <button
            key={o.value}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled}
            tabIndex={i === tabStop ? 0 : -1}
            onClick={() => onChange(o.value)}
            onKeyDown={onKeyDown}
            className={cn(
              "flex items-center gap-2 rounded-md border px-3 py-2 text-left text-sm transition",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
              "focus-visible:ring-offset-background disabled:opacity-60",
              selected
                ? "border-primary bg-primary/10 font-medium"
                : "bg-card hover:bg-accent",
            )}
          >
            {selected ? (
              <Check className="size-4 shrink-0 text-primary" aria-hidden />
            ) : (
              <span className="size-4 shrink-0" aria-hidden />
            )}
            <span className="min-w-0">{o.label}</span>
          </button>
        );
      })}
    </div>
  );
}
