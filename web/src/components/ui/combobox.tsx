import { forwardRef, useEffect, useId, useRef, useState } from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export interface ComboboxItem {
  /** The text written into the field when picked, and matched against as you type. */
  label: string;
  /** Optional right-aligned muted note, e.g. a code ("ICD-10 E11"). */
  hint?: string;
}

interface ComboboxProps {
  value: string;
  onChange: (value: string) => void;
  items: ComboboxItem[];
  placeholder?: string;
  id?: string;
  required?: boolean;
  autoFocus?: boolean;
  /** The phone keyboard to show, e.g. "email". */
  inputMode?: "email";
  maxResults?: number;
  className?: string;
  /**
   * Whether to filter `items` by a case-insensitive substring match on the typed
   * value (default `true`). Set `false` when `items` are already filtered upstream
   * (e.g. by a server-side search) — the list is shown as-is, while the open/close
   * state, exact-match hiding, keyboard navigation, and `maxResults` still apply.
   */
  filter?: boolean;
  /** Keep an exact result selectable until a coded picker has captured the choice. */
  hideExactMatch?: boolean;
  /** Whether the first suggestion starts highlighted, so Enter picks it (default `true`). Set
   *  `false` where a wrong pick is worse than no pick, such as an address health data is sent
   *  to: only an arrow key highlights a suggestion, and Enter keeps what was typed until then. */
  highlightFirst?: boolean;
  /** Notified when the suggestion popover becomes VISIBLE or hidden — so a parent dialog can
   *  guard its own Escape handling (a stray Escape must close the popover, not the whole
   *  dialog). Reports false on unmount, so a guard never outlives the field. */
  onOpenChange?: (open: boolean) => void;
  /** An inline field error owned by the caller (the input is marked invalid and
   *  described by it). */
  "aria-invalid"?: boolean;
  "aria-describedby"?: string;
}

/**
 * A free-text input with a visible suggestion dropdown — a reliable replacement
 * for the native `<datalist>`, which often fails to surface suggestions
 * (especially inside a modal dialog). Typing always works; suggestions appear as a
 * list you can click or arrow-key through. By default it substring-matches `label`
 * (case-insensitive); pass `filter={false}` to show server-filtered `items` as-is.
 */
export const Combobox = forwardRef<HTMLInputElement, ComboboxProps>(function Combobox({
  value,
  onChange,
  items,
  placeholder,
  id,
  required,
  autoFocus,
  inputMode,
  maxResults = 8,
  className,
  filter = true,
  hideExactMatch = true,
  highlightFirst = true,
  onOpenChange,
  "aria-invalid": ariaInvalid,
  "aria-describedby": ariaDescribedBy,
}, ref) {
  const [open, setOpen] = useState(false);
  // The suggestion the person moved to, by its key: when the list changes underneath (a slow
  // read lands), the highlight stays on that suggestion or goes away, never onto another.
  const [chosen, setChosen] = useState<string | null>(null);
  const listboxId = useId();
  const wrapRef = useRef<HTMLDivElement>(null);

  const q = value.trim().toLowerCase();
  // With `filter` off, trust the upstream-filtered list (don't re-filter or hide on
  // empty); otherwise substring-match the label as you type.
  const matches = filter
    ? q.length === 0
      ? []
      : items.filter((it) => it.label.toLowerCase().includes(q))
    : items;
  // Once the field exactly equals a single match, there's nothing left to suggest.
  const exact = matches.length === 1 && matches[0].label.toLowerCase() === q;
  const shown = exact && hideExactMatch ? [] : matches.slice(0, maxResults);
  const unset = highlightFirst ? 0 : -1;
  // Two suggestions may share a label (two doctors, one clinic address): number the repeats.
  const keys = shown.map((it, i) => `${shown.slice(0, i).filter((o) => o.label === it.label).length}:${it.label}`);
  const chosenIndex = chosen === null ? -1 : keys.indexOf(chosen);
  const active = chosenIndex === -1 ? unset : chosenIndex;
  // What the user can SEE: `open` alone turns true on focus even with nothing to suggest, and a
  // parent guarding on it swallowed every later Escape.
  const visible = open && shown.length > 0;
  useEffect(() => {
    onOpenChange?.(visible);
  }, [visible, onOpenChange]);
  // A field that unmounts while open (the parent switched it away) must not leave the guard on.
  useEffect(() => () => onOpenChange?.(false), [onOpenChange]);

  // A new text or a reopened list starts over.
  useEffect(() => setChosen(null), [value, open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [open]);

  const pick = (label: string) => {
    onChange(label);
    setOpen(false);
  };

  return (
    <div ref={wrapRef} className="relative">
      <Input
        ref={ref}
        id={id}
        required={required}
        autoFocus={autoFocus}
        inputMode={inputMode}
        value={value}
        placeholder={placeholder}
        autoComplete="off"
        role="combobox"
        aria-expanded={visible}
        aria-autocomplete="list"
        aria-controls={visible ? listboxId : undefined}
        aria-activedescendant={visible && shown[active] ? `${listboxId}-option-${active}` : undefined}
        aria-invalid={ariaInvalid || undefined}
        aria-describedby={ariaDescribedBy}
        className={className}
        onChange={(e) => {
          onChange(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        // Focus leaving the field (a Tab, not only a click elsewhere) closes it. A pick still
        // lands: the list takes mousedown with preventDefault, so pressing in it fires no blur.
        onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          // Escape closes a VISIBLE popover first — and must not also reach an enclosing dialog
          // (a stray Escape in the custom-name field used to close the whole Add-measurement
          // dialog and discard everything typed).
          if (e.key === "Escape") {
            if (visible) {
              // stopImmediatePropagation, not just React's stopPropagation: an enclosing Radix
              // dialog listens for Escape on the document, so only stopping the native event
              // reaches it. With nothing showing we let Escape bubble so it can close
              // the dialog as usual.
              e.stopPropagation();
              e.nativeEvent.stopImmediatePropagation();
              setOpen(false);
            }
            return;
          }
          if (shown.length === 0) {
            if (e.key === "ArrowDown") setOpen(true);
            return;
          }
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setChosen(keys[Math.min(active + 1, shown.length - 1)]);
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setChosen(keys[Math.max(active - 1, unset)] ?? null);
          } else if (e.key === "Enter") {
            if (open) {
              // With nothing highlighted, Enter only closes the list: a form around the field
              // must not submit while the person may still be choosing.
              e.preventDefault();
              if (shown[active]) pick(shown[active].label);
              else setOpen(false);
            }
          }
        }}
      />
      {visible && (
        <ul
          id={listboxId}
          role="listbox"
          // A scrollable list is a Tab stop in Chromium, but it closes as the field loses focus:
          // the Tab would land on nothing.
          tabIndex={-1}
          // Keep focus in the field while pressing anywhere in the list (its scrollbar too), so
          // the blur-close above never shuts it mid-interaction.
          onMouseDown={(e) => e.preventDefault()}
          className="absolute z-50 mt-1 max-h-60 w-full overflow-auto rounded-lg border bg-card py-1 text-card-foreground shadow-lg"
        >
          {shown.map((it, i) => (
            <li
              key={keys[i]}
              id={`${listboxId}-option-${i}`}
              role="option"
              aria-selected={i === active}
              // mousedown (not click) so we pick before the input's blur fires.
              onMouseDown={(e) => {
                e.preventDefault();
                pick(it.label);
              }}
              onMouseEnter={highlightFirst ? () => setChosen(keys[i]) : undefined}
              className={cn(
                "flex cursor-pointer items-center justify-between gap-3 px-3 py-1.5 text-sm hover:bg-accent hover:text-accent-foreground",
                i === active && "bg-accent text-accent-foreground",
              )}
            >
              <span className="truncate">{it.label}</span>
              {it.hint && <span className="shrink-0 text-xs text-muted-foreground">{it.hint}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
});
