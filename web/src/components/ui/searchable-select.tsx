import { Fragment, useEffect, useId, useMemo, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { Input } from "@/components/ui/input";
import { buildSearchIndex, foldForSearch, rankIndex } from "@/lib/optionSearch";
import { useEscapeToClose } from "@/lib/useEscapeToClose";
import { cn } from "@/lib/utils";

export interface SelectOption {
  /** The stable value committed on pick (e.g. an ISO country code or IANA zone). */
  value: string;
  /** The text shown in the field and matched against as you type. */
  label: string;
  /** Optional right-aligned muted note (e.g. the country code next to its name). */
  hint?: string;
  keywords?: string[];
  /** The heading this option stands under while the list isn't searched. Options of one group are
   *  adjacent; the same value may appear in two groups. */
  group?: string;
}

interface SearchableSelectProps {
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  placeholder?: string;
  id?: string;
  className?: string;
  "aria-label"?: string;
  autoFocus?: boolean;
  /** With `createLabel`, a last row that takes the typed words as a new choice. */
  onCreate?: (typed: string) => void;
  createLabel?: (typed: string) => string;
  /** After every pick (the current value too) and after Escape. */
  onClose?: () => void;
}

const CREATE = "\u0000create";

/**
 * A searchable dropdown that only ever commits a value from `options` — **no free text**.
 * You type to filter; picking (click / Enter) commits that option's `value`. Blur or
 * Escape reverts the visible text to the current selection's label, so a partial or
 * unknown query never leaks out as a value. Used for the strict country + timezone
 * pickers in Settings (the backend validates these too). Distinct from `Combobox`, which
 * is deliberately free-text-with-suggestions.
 */
export function SearchableSelect({
  value,
  onChange,
  options,
  placeholder,
  id,
  className,
  "aria-label": ariaLabel,
  autoFocus,
  onCreate,
  createLabel,
  onClose,
}: SearchableSelectProps) {
  const selectedLabel = useMemo(
    () => options.find((o) => o.value === value)?.label ?? "",
    [options, value],
  );
  const [query, setQuery] = useState(selectedLabel);
  const [searching, setSearching] = useState(false);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [scrollRequest, setScrollRequest] = useState(0);
  const generatedId = useId();
  const listboxId = `${id ?? generatedId}-listbox`;
  const activeOption = useRef<HTMLLIElement>(null);
  const listContainer = useRef<HTMLDivElement>(null);
  const scrollRequested = useRef(false);
  const selectOnMouseUp = useRef(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  // Keep the field text in sync when the selection changes from outside (or options load),
  // and re-anchor the highlight on it: the list just reset to the full browse order, so a
  // stale index would point at another row (row 0 is "Not set" in Settings).
  const valueIndex = useMemo(() => options.findIndex((o) => o.value === value), [options, value]);
  useEffect(() => {
    setQuery(selectedLabel);
    setSearching(false);
  }, [value, selectedLabel]);
  // Options that arrive during a search leave the typed words and their results alone.
  useEffect(() => {
    if (searching) return;
    setActive(valueIndex);
    scrollRequested.current = true;
  }, [searching, valueIndex]);

  // Opening offers the full browse list; typing ranks labels, aliases and exact codes,
  // even when the typed query happens to equal the current selection's label.
  const index = useMemo(() => buildSearchIndex([...new Map(options.map((o) => [o.value, o])).values()],
    Object.fromEntries(options.map((o) => [o.value, o.keywords ?? []]))), [options]);
  const typed = query.trim();
  const matches = useMemo(() => {
    if (!open) return [];
    if (!searching) return options;
    const found: SelectOption[] = rankIndex(index, query);
    if (!onCreate || !createLabel) return found;
    const known = options.some((o) => foldForSearch(o.label) === foldForSearch(typed));
    return !known ? [...found, { value: CREATE, label: createLabel(typed) }] : found;
  }, [open, query, typed, searching, index, options, onCreate, createLabel]);
  const noMatches = open && searching && matches.length === 0 ? `No matches for “${query}”` : "";

  useEffect(() => {
    if (!open || !scrollRequested.current) return;
    scrollRequested.current = false;
    const container = listContainer.current;
    const option = activeOption.current;
    if (container === null || option === null) return;
    // block: "nearest", confined to the popup: scrollIntoView can scroll the window too.
    const top = option.offsetTop;
    const bottom = top + option.offsetHeight;
    container.scrollTop = top < container.scrollTop ? top
      : bottom > container.scrollTop + container.clientHeight ? bottom - container.clientHeight
        : container.scrollTop;
  }, [open, active, query, searching, scrollRequest]);

  const openList = () => {
    scrollRequested.current = true;
    setOpen(true);
    setSearching(false);
    setActive(valueIndex);
  };

  const revert = () => {
    setQuery(selectedLabel);
    setSearching(false);
  };
  useEscapeToClose(open, wrapRef, () => {
    setOpen(false);
    revert();
    selectOnMouseUp.current = false;
    onClose?.();
  });
  const pick = (opt: SelectOption) => {
    if (opt.value === CREATE) { onCreate?.(typed); setOpen(false); onClose?.(); return; }
    if (opt.value !== value) onChange(opt.value);
    setQuery(opt.label);
    setSearching(false);
    setOpen(false);
    onClose?.();
  };

  return (
    <div ref={wrapRef} className={cn("relative", className)}>
      <Input
        id={id}
        value={query}
        autoFocus={autoFocus}
        placeholder={placeholder}
        autoComplete="off"
        role="combobox"
        aria-label={ariaLabel}
        aria-expanded={open}
        aria-autocomplete="list"
        aria-controls={listboxId}
        aria-activedescendant={open && matches[active] ? `${listboxId}-option-${active}` : undefined}
        className="pr-9"
        onChange={(e) => {
          setQuery(e.target.value);
          const hasQuery = foldForSearch(e.target.value) !== "";
          setSearching(hasQuery);
          setOpen(true);
          setActive(hasQuery ? 0 : valueIndex);
          scrollRequested.current = true;
          selectOnMouseUp.current = false;
        }}
        onFocus={(e) => {
          e.currentTarget.select();
          selectOnMouseUp.current = true;
          openList();
        }}
        onMouseDown={(e) => {
          if (!open && document.activeElement === e.currentTarget) selectOnMouseUp.current = true;
        }}
        // Mouseup can undo select-all after click-focus or reopening a focused input.
        onMouseUp={(e) => {
          if (selectOnMouseUp.current) e.preventDefault();
          selectOnMouseUp.current = false;
        }}
        onClick={(e) => {
          if (!open) {
            e.currentTarget.select();
            selectOnMouseUp.current = true;
            openList();
          }
        }}
        // Option clicks preventDefault on mousedown (below), so they don't fire this blur;
        // a genuine blur (tab / click elsewhere) closes and reverts to the committed value.
        onBlur={() => {
          setOpen(false);
          revert();
          selectOnMouseUp.current = false;
        }}
        onKeyDown={(e) => {
          selectOnMouseUp.current = false;
          if (e.key === "ArrowDown") {
            e.preventDefault();
            if (!open) openList();
            else {
              const next = Math.min(active + 1, matches.length - 1);
              scrollRequested.current = true;
              setActive(next);
              setScrollRequest((request) => request + 1);
            }
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            if (!open) openList();
            else {
              const next = Math.max(active - 1, 0);
              scrollRequested.current = true;
              setActive(next);
              setScrollRequest((request) => request + 1);
            }
          } else if (e.key === "Enter") {
            // Opening highlights the committed option; Enter there only closes, so a bare
            // Enter cannot accidentally commit a leading empty "clear" option.
            if (open && active >= 0 && matches[active]) {
              e.preventDefault();
              pick(matches[active]);
            }
          }
        }}
      />
      <ChevronDown aria-hidden="true" className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
      {open && (
        // A scrollable box is a Tab stop in Chromium, but this one closes as the field loses focus:
        // the Tab would land on nothing.
        <div ref={listContainer} tabIndex={-1} className="absolute z-50 mt-1 max-h-60 w-full overflow-auto rounded-lg border bg-card py-1 text-card-foreground shadow-lg">
          <ul
            id={listboxId}
            role="listbox"
          >
            {matches.map((o, i) => (
              <Fragment key={`${searching ? "" : o.group ?? ""}:${o.value}`}>
              {!searching && o.group && o.group !== matches[i - 1]?.group && (
                <li role="presentation" className="px-3 pb-1 pt-3 text-xs font-medium text-muted-foreground">{o.group}</li>
              )}
              <li
                id={`${listboxId}-option-${i}`}
                ref={i === active ? activeOption : undefined}
                role="option"
                aria-selected={i === active}
                // mousedown + preventDefault: pick without blurring the input first.
                onMouseDown={(e) => {
                  e.preventDefault();
                  pick(o);
                }}
                onMouseEnter={() => {
                  scrollRequested.current = false;
                  setActive(i);
                }}
                className={cn(
                  "flex cursor-pointer items-center justify-between gap-3 px-3 py-1.5 text-sm",
                  i === active && "bg-accent text-accent-foreground",
                )}
              >
                <span className="truncate">{o.label}</span>
                <span className="flex shrink-0 items-center gap-2">
                  {o.hint && <span className="text-xs text-muted-foreground">{o.hint}</span>}
                  {o.value === value && <Check aria-hidden="true" className="size-4" />}
                </span>
              </li>
              </Fragment>
            ))}
          </ul>
          {noMatches && <p aria-hidden="true" className="px-3 py-1.5 text-sm text-muted-foreground">{noMatches}</p>}
        </div>
      )}
      <p role="status" aria-live="polite" className="sr-only">{noMatches}</p>
    </div>
  );
}
