import { type KeyboardEvent, useRef } from "react";
import { Badge, cx } from "@/components/ui";

export interface TabItem {
  key: string;
  label: string;
  count?: number;
}

export interface TabsProps {
  items: TabItem[];
  active: string;
  onChange: (key: string) => void;
  label: string;
}

export function Tabs({ items, active, onChange, label }: TabsProps) {
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    const next = (index + step + items.length) % items.length;
    onChange(items[next].key);
    tabs.current[next]?.focus();
  };
  return (
    <div role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto border-b border-border pb-2">
      {items.map((item, index) => (
        <button
          key={item.key}
          ref={(el) => {
            tabs.current[index] = el;
          }}
          type="button"
          role="tab"
          aria-selected={item.key === active}
          tabIndex={item.key === active ? 0 : -1}
          onClick={() => onChange(item.key)}
          onKeyDown={(event) => onKeyDown(event, index)}
          className={cx(
            "inline-flex min-h-11 items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-sm font-medium transition",
            item.key === active ? "bg-primary/10 text-primary" : "hover:bg-muted",
          )}
        >
          {item.label}
          {item.count !== undefined && <> <Badge>{item.count}</Badge></>}
        </button>
      ))}
    </div>
  );
}
