import { useCallback, useLayoutEffect, useRef, useState, type HTMLAttributes, type ReactNode } from "react";
import { hubBreakpoint, hubColumns, hubUsesConfiguredHeight, type HubTilePresentation } from "@/lib/hubs";
import type { HubTile as HubTileConfig } from "@/lib/hubTypes";
import { cn } from "@/lib/utils";

/** Container width, falling back to the window's before the first measure (and in jsdom). */
function useElementWidth(ref: React.RefObject<HTMLDivElement | null>): number {
  const [width, setWidth] = useState(() => (typeof window === "undefined" ? 1024 : window.innerWidth));
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const w = el.getBoundingClientRect().width;
      if (w > 0) setWidth(w);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
  return width;
}

/**
 * The hub grid: ordered, sized tiles — 4 columns on desktop, 2 on tablet, 1 on a
 * phone, via the `hubColumns` twin. Only content/editing retains the preferred height. PURE.
 */
export function HubGrid({
  tiles,
  renderTile,
  itemProps,
  scopeKey,
  editing = false,
}: {
  tiles: HubTileConfig[];
  scopeKey: string;
  editing?: boolean;
  renderTile: (tile: HubTileConfig, index: number, onPresentation: (state: HubTilePresentation) => void) => ReactNode;
  itemProps?: (tile: HubTileConfig) => HTMLAttributes<HTMLDivElement>;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const breakpoint = hubBreakpoint(useElementWidth(ref));
  const { columns } = hubColumns("full", breakpoint);
  return (
    <div ref={ref} className="grid items-start gap-4" style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
      {tiles.map((tile, i) => {
        const { span } = hubColumns(tile.width, breakpoint);
        const extra = itemProps?.(tile) ?? {};
        return (
          <HubGridCell key={JSON.stringify([scopeKey, tile.id, tile.window])}
            tile={tile} index={i} span={span} editing={editing} extra={extra} renderTile={renderTile} />
        );
      })}
    </div>
  );
}

function HubGridCell({ tile, index, span, editing, extra, renderTile }: {
  tile: HubTileConfig;
  index: number;
  span: number;
  editing: boolean;
  extra: HTMLAttributes<HTMLDivElement>;
  renderTile: Parameters<typeof HubGrid>[0]["renderTile"];
}) {
  const [presentation, setPresentation] = useState<HubTilePresentation>("loading");
  const active = useRef(true);
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const report = useCallback((state: HubTilePresentation) => {
    if (active.current) setPresentation(state);
  }, []);
  const sized = hubUsesConfiguredHeight(presentation, editing);
  return (
    <div {...extra} data-tile-id={tile.id} data-presentation={presentation}
      className={cn("min-h-0 min-w-0 self-start", sized && (tile.height === "tall" ? "min-h-[28rem]" : "min-h-[14rem]"), extra.className)}
      style={{ gridColumn: `span ${span} / span ${span}`, ...extra.style }}>
      {renderTile(tile, index, report)}
    </div>
  );
}
