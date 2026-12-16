import { useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { DATE_GRID_KEYS, dateGridFallback, dateGridMove, type DateGridLayout } from "@/lib/dateGrid";
import { formatDate } from "@/lib/utils";

/** One focus owner for month and history grids, including their sheet return targets. */
export function useDateGrid(start: string, end: string, today: string, layout: DateGridLayout, onPage?: (date: string) => void) {
  const [date, setDate] = useState(() => dateGridFallback(today, start, end));
  const active = dateGridFallback(date, start, end);
  const buttons = useRef(new Map<string, HTMLButtonElement>());
  const pendingFocus = useRef(false);
  const hadFocus = useRef(false);
  const range = useRef(`${start}/${end}`);
  const [announcement, setAnnouncement] = useState("");
  useLayoutEffect(() => {
    if (range.current !== `${start}/${end}`) {
      range.current = `${start}/${end}`;
      setAnnouncement(`Visible dates: ${formatDate(start)} to ${formatDate(end)}. Active date: ${formatDate(active, {day:"numeric", month:"long", year:"numeric"})}.`);
      if (active !== date) setDate(active);
    }
    if (pendingFocus.current || (hadFocus.current && active !== date)) {
      buttons.current.get(active)?.focus();
      pendingFocus.current = false;
    }
  }, [start, end, active, date]);
  const focus = () => buttons.current.get(active)?.focus();
  return {
    active, announcement, focus,
    activate: (value: string) => setDate(dateGridFallback(value, start, end)),
    button: (value: string) => ({
      ref: (node: HTMLButtonElement | null) => { if (node) buttons.current.set(value, node); else buttons.current.delete(value); },
      tabIndex: value === active ? 0 : -1,
      onFocus: () => { hadFocus.current = true; setDate(value); },
      onBlur: () => { hadFocus.current = false; },
      onKeyDown: (event: KeyboardEvent<HTMLButtonElement>) => {
        if (!DATE_GRID_KEYS.includes(event.key)) return;
        event.preventDefault();
        const next = dateGridMove(value, event.key, layout, start, end, layout === "month" ? 1 : 0);
        pendingFocus.current = true;
        if (layout === "month" && event.key.startsWith("Page")) onPage?.(next);
        setDate(next);
        if (next === active) { pendingFocus.current = false; focus(); }
      },
    }),
  };
}
