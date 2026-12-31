import { Activity, Droplet, Footprints, PenLine, Scale, Search, Wind, type LucideIcon } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { customMetricNames, latestReadingHints, measurementOptions, METRIC_GROUPS, recentTypedSeries, shortcutSeries, type UnitAccount } from "@/lib/measurementPicker";
import { seriesLabel } from "@/lib/schedule";
import type { Measurement, MetricType } from "@/lib/types";
import { cn, today } from "@/lib/utils";

const GROUP_ICONS: LucideIcon[] = [Activity, Scale, Wind, Droplet, Footprints];
const seriesIcon = (series: string) => GROUP_ICONS[METRIC_GROUPS.findIndex((g) => g.metrics.includes(series as MetricType))] ?? PenLine;

const TILE = "flex min-h-20 flex-col items-center justify-center gap-1 rounded-lg border-[1.5px] border-transparent bg-muted px-1 py-2 text-center text-xs";

/**
 * What the reading measures: three tiles and "All", which opens the searchable list.
 * TWIN: Android / iOS `MeasurementPicker`.
 */
export function MeasurementPicker({ opened, picked, readings, user, disabled, onPick, onCreate }: {
  /** The series key the form opened on; it keeps the first tile. */
  opened: string;
  picked: string;
  /** Undefined until the person's recent readings have arrived: the two later tiles stay blank, so
   *  none changes under a finger. */
  readings: readonly Measurement[] | undefined;
  user: UnitAccount;
  disabled?: boolean;
  onPick: (series: string) => void;
  /** Starts a new series with the typed name. */
  onCreate: (name: string) => void;
}) {
  const name = useId();
  const group = useRef<HTMLDivElement>(null);
  const [listOpen, setListOpen] = useState(false);
  const recent = useMemo(() => recentTypedSeries(readings ?? []), [readings]);
  const day = today();
  const options = useMemo(() => measurementOptions(recent, customMetricNames(readings ?? []), latestReadingHints(readings ?? [], user, day)),
    [recent, readings, user, day]);
  const tiles: (string | null)[] = readings ? shortcutSeries(opened, picked, recent) : [picked, null, null];
  const close = () => {
    setListOpen(false);
    group.current?.querySelector<HTMLInputElement>("input:checked")?.focus();
  };
  return (
    <div ref={group} className="space-y-2">
      <p id={`${name}-label`} className="text-sm font-medium">Measurement</p>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(4rem,1fr))] gap-2">
        <div role="radiogroup" aria-labelledby={`${name}-label`} className="contents">
          {tiles.map((series, i) => {
            if (series === null) return <div key={i} aria-hidden="true" className={TILE} />;
            const Icon = seriesIcon(series);
            return (
              <label key={i} className={cn(TILE, "relative has-[:checked]:border-primary has-[:checked]:bg-accent has-[:checked]:font-semibold has-[:disabled]:opacity-50 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring")}>
                <input type="radio" className="absolute inset-0 size-full cursor-pointer opacity-0 disabled:cursor-default" name={name} value={series} checked={series === picked} disabled={disabled}
                  onChange={() => { setListOpen(false); onPick(series); }} />
                <Icon aria-hidden="true" className={cn("size-5", series === picked ? "text-primary" : "text-muted-foreground")} />
                <span className="max-w-full break-words">{seriesLabel(series)}</span>
              </label>
            );
          })}
        </div>
        <button type="button" className={cn(TILE, "focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50")} aria-label="All measurements" aria-expanded={listOpen}
          // Keeps the focus in the open search box, so its blur doesn't close the list just before this reopens it.
          onMouseDown={(e) => { if (listOpen) e.preventDefault(); }}
          disabled={disabled} onClick={() => setListOpen((o) => !o)}>
          <Search aria-hidden="true" className="size-5 text-muted-foreground" />
          <span>All</span>
        </button>
      </div>
      {listOpen && !disabled && (
        <div onBlur={() => setListOpen(false)}>
          <SearchableSelect
            aria-label="Search measurements"
            autoFocus
            value={picked}
            options={options}
            onChange={onPick}
            onCreate={onCreate}
            onClose={close}
            createLabel={(typed) => `Add “${typed}” as your own measurement`}
          />
        </div>
      )}
    </div>
  );
}
