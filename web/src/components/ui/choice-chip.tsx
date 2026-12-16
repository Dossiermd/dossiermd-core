import { Check } from "lucide-react";
import { cn } from "@/lib/utils";

/**
 * The canonical pill-shaped choice control.
 *
 * Two flavours, because the semantics differ and assistive tech needs to know which is which:
 *
 * - `ChoiceChip` — an independent toggle (pick any number). Exposes `aria-pressed`.
 * - `ChoiceChipGroup` — pick exactly one from a set. Renders a `radiogroup` of `radio`s with
 *   `aria-checked`, and roving arrow-key navigation the way a native radio group behaves.
 *
 * Both show selection with a check glyph as well as colour: colour alone fails WCAG 1.4.1 and
 * disappears entirely in the app's high-contrast mode.
 */

const base =
  "inline-flex items-center gap-1 rounded-full border px-3 py-1 text-sm capitalize transition-colors " +
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 " +
  "focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50";
const on = "border-primary bg-primary/10 text-primary";
const off = "border-border bg-card hover:bg-muted";

export function ChoiceChip({
  selected,
  onToggle,
  children,
  disabled,
  className,
}: {
  selected: boolean;
  onToggle: () => void;
  children: React.ReactNode;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={disabled}
      onClick={onToggle}
      className={cn(base, selected ? on : off, className)}
    >
      {selected && <Check className="size-3.5 shrink-0" aria-hidden />}
      {children}
    </button>
  );
}

export interface ChoiceOption<T extends string> {
  value: T;
  label: string;
}

export function ChoiceChipGroup<T extends string>({
  label,
  options,
  value,
  onChange,
  disabled,
  className,
}: {
  /** Accessible name for the group — what the set of options is choosing between. */
  label: string;
  options: ChoiceOption<T>[];
  value: T;
  onChange: (next: T) => void;
  disabled?: boolean;
  className?: string;
}) {
  const move = (delta: number) => {
    const i = options.findIndex((o) => o.value === value);
    const next = options[(i + delta + options.length) % options.length];
    if (next) onChange(next.value);
  };

  return (
    <div role="radiogroup" aria-label={label} className={cn("flex flex-wrap gap-1.5", className)}>
      {options.map((o) => {
        const selected = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={selected}
            // Roving tabindex: the group is one tab stop, arrows move within it.
            tabIndex={selected ? 0 : -1}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                e.preventDefault();
                move(1);
              } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                e.preventDefault();
                move(-1);
              }
            }}
            className={cn(base, selected ? on : off)}
          >
            {selected && <Check className="size-3.5 shrink-0" aria-hidden />}
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
