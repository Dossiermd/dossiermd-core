import { X } from "lucide-react";
import type { ReactNode } from "react";
import { SeriesPicker } from "@/components/hubs/SeriesPicker";
import { Button } from "@/components/ui/button";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import {
  HUB_WINDOW_PRESETS,
  sameRef,
  selToHubWindow,
  seriesAllowed,
  SIZE_OPTIONS,
  sizeKey,
  STAT_LABELS,
  type StatKind,
  type TileDraft,
  type WindowPresetKey,
} from "@/lib/hubEditor";
import { HubCopy } from "@/lib/hubs";
import type { HubSeries, HubWindow, SeriesRef } from "@/lib/hubTypes";
import { SCREENINGS } from "@/lib/screening";
import { TIME_RANGE_PRESETS } from "@/lib/timeRange";

function Check({ id, label, checked, onChange }: { id: string; label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label htmlFor={id} className="flex items-center gap-2 text-sm">
      <input id={id} type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

function Checklist({
  legend,
  hint,
  options,
  value,
  onChange,
}: {
  legend: string;
  hint?: string;
  options: { key: string; label: string }[];
  value: string[];
  onChange: (v: string[]) => void;
}) {
  return (
    <fieldset className="space-y-1.5">
      <legend className="text-sm font-medium">{legend}</legend>
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      {options.length === 0 ? (
        <p className="text-xs text-muted-foreground">{HubCopy.noSelectableItems}</p>
      ) : (
        options.map((o) => (
          <label key={o.key} className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={value.includes(o.key)}
              onChange={(e) => onChange(e.target.checked ? [...value, o.key] : value.filter((k) => k !== o.key))}
            />
            {o.label}
          </label>
        ))
      )}
    </fieldset>
  );
}

/** A custom range as typed so far; flipped into order once both ends exist. */
function partialRange(start: string, end: string): HubWindow {
  return start && end ? selToHubWindow({ preset: "custom", start, end }) : { preset: null, start: start || null, end: end || null };
}

/**
 * The per-kind settings for one tile. Every value lands in a flat
 * `TileDraft`; `draftToTile` later keeps only this kind's fields.
 */
export function TileConfigForm({
  draft,
  onChange,
  series,
  packs,
}: {
  draft: TileDraft;
  onChange: (d: TileDraft) => void;
  series: HubSeries[];
  packs: { key: string; label: string }[];
}) {
  const set = (patch: Partial<TileDraft>) => onChange({ ...draft, ...patch });
  const titled = (label: string): Partial<TileDraft> => (draft._titleTouched ? {} : { title: label });
  const ofDomain = (d: SeriesRef["domain"]) =>
    series.filter((s) => s.ref.domain === d).map((s) => ({ key: s.ref.key, label: s.label }));
  /** The compare tile's 1–4 series. */
  const refList = (list: SeriesRef[]) => (
    <div className="space-y-2">
      {list.map((ref, i) => (
        <div key={i} className="flex items-end gap-2">
          <div className="min-w-0 flex-1">
            <SeriesPicker
              id={`tile-refs-${i}`}
              label={`Series ${i + 1}`}
              series={series}
              value={ref}
              onChange={(s) => set({ refs: list.map((r, j) => (j === i ? s.ref : r)) })}
              allowed={(s) => seriesAllowed(draft.kind, draft.stat, s)}
            />
          </div>
          <Button type="button" variant="ghost" size="icon" aria-label={`Remove series ${i + 1}`} onClick={() => set({ refs: list.filter((_, j) => j !== i) })}>
            <X />
          </Button>
        </div>
      ))}
      {list.length < 4 && (
        <SeriesPicker
          id="tile-refs-add"
          label={list.length ? "Add another series" : "Series"}
          series={series}
          value={null}
          onChange={(s) => set({ refs: [...list, s.ref] })}
          allowed={(s) => seriesAllowed(draft.kind, draft.stat, s) && !list.some((r) => sameRef(r, s.ref))}
        />
      )}
    </div>
  );

  let body: ReactNode;
  switch (draft.kind) {
    case "stat":
      body = (
        <>
          <SeriesPicker id="tile-series" label="Series" series={series} value={draft.ref} onChange={(s) => set({ ref: s.ref, ...titled(s.label) })} allowed={(s) => seriesAllowed("stat", draft.stat, s)} />
          <Field label="Show" htmlFor="tile-stat">
            <Select id="tile-stat" value={draft.stat ?? "latest"} onChange={(e) => set({ stat: e.target.value as StatKind })}>
              {(Object.keys(STAT_LABELS) as StatKind[]).map((k) => (
                <option key={k} value={k} disabled={k === "in_range_pct" && !!draft.ref && draft.ref.domain !== "measurement"}>
                  {STAT_LABELS[k]}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Compare with" htmlFor="tile-compare">
            <Select id="tile-compare" value={draft.compare ?? "none"} onChange={(e) => set({ compare: e.target.value as "none" | "previous_period" })}>
              <option value="none">Nothing</option>
              <option value="previous_period">The previous period</option>
            </Select>
          </Field>
        </>
      );
      break;
    case "chart":
      body = (
        <>
          <SeriesPicker id="tile-series" label="Series" series={series} value={draft.ref} onChange={(s) => set({ ref: s.ref, ...titled(s.label) })} allowed={(s) => seriesAllowed("chart", undefined, s)} />
          <Check id="tile-regimen" label="Show medication changes" checked={draft.regimen ?? false} onChange={(v) => set({ regimen: v })} />
          <Check id="tile-annotations" label="Show chart notes" checked={draft.annotations ?? true} onChange={(v) => set({ annotations: v })} />
        </>
      );
      break;
    case "adherence":
    case "medications":
      body = (
        <>
          {draft.kind === "adherence" && (
            <Field label="Include" htmlFor="tile-item-kind">
              <Select id="tile-item-kind" value={draft.item_kind ?? ""} onChange={(e) => set({ item_kind: (e.target.value || null) as TileDraft["item_kind"] })}>
                <option value="">Medications and supplements</option>
                <option value="medication">Medications only</option>
                <option value="supplement">Supplements only</option>
              </Select>
            </Field>
          )}
          <Checklist
            legend="Which ones"
            hint="Leave all unticked to include every active one."
            options={ofDomain("supplement")}
            value={draft.supplement_ids ?? []}
            onChange={(v) => set({ supplement_ids: v })}
          />
        </>
      );
      break;
    case "lab_trend":
      body = (
        <SeriesPicker
          id="tile-analyte"
          label="Lab test"
          series={series.filter((s) => s.ref.domain === "lab")}
          value={draft.analyte ? { domain: "lab", key: draft.analyte } : null}
          onChange={(s) => set({ analyte: s.ref.key, ...titled(s.label) })}
        />
      );
      break;
    case "appointments":
      body = (
        <Field label="Look ahead (days)" htmlFor="tile-days-ahead" hint="Between 1 and 90.">
          <Input id="tile-days-ahead" type="number" min={1} max={90} value={draft.days_ahead ?? 30} onChange={(e) => set({ days_ahead: Number(e.target.value) })} />
        </Field>
      );
      break;
    case "note":
      body = (
        <Field label="Note" htmlFor="tile-text" hint={`${(draft.text ?? "").length} / 2000`}>
          <Textarea id="tile-text" rows={5} maxLength={2000} value={draft.text ?? ""} onChange={(e) => set({ text: e.target.value })} />
        </Field>
      );
      break;
    case "overlay": {
      const rows = draft.series ?? [];
      body = (
        <>
          {rows.map((row, i) => (
            <div key={i} className="flex items-end gap-2">
              <div className="min-w-0 flex-1">
                <SeriesPicker id={`tile-overlay-${i}`} label={`Series ${i + 1}`} series={series} value={row.ref} onChange={(s) => set({ series: rows.map((r, j) => (j === i ? { ...r, ref: s.ref } : r)) })} />
              </div>
              <Field label="Axis" htmlFor={`tile-axis-${i}`}>
                <Select id={`tile-axis-${i}`} value={row.axis} onChange={(e) => set({ series: rows.map((r, j) => (j === i ? { ...r, axis: e.target.value as "left" | "right" } : r)) })}>
                  <option value="left">Left</option>
                  <option value="right">Right</option>
                </Select>
              </Field>
              <Button type="button" variant="ghost" size="icon" aria-label={`Remove series ${i + 1}`} onClick={() => set({ series: rows.filter((_, j) => j !== i) })}>
                <X />
              </Button>
            </div>
          ))}
          {rows.length < 4 && (
            <SeriesPicker
              id="tile-overlay-add"
              label={rows.length ? "Add another series" : "Series"}
              series={series}
              value={null}
              onChange={(s) => set({ series: [...rows, { ref: s.ref, axis: rows.length === 0 ? "left" : "right" }] })}
              allowed={(s) => !rows.some((r) => sameRef(r.ref, s.ref))}
            />
          )}
          <Checklist
            legend="Markers"
            options={[
              { key: "episodes", label: HubCopy.markerEpisodes },
              { key: "regimen_changes", label: HubCopy.markerRegimenChanges },
              { key: "annotations", label: HubCopy.markerAnnotations },
            ]}
            value={draft.markers ?? []}
            onChange={(v) => set({ markers: v as TileDraft["markers"] })}
          />
        </>
      );
      break;
    }
    case "correlation":
      body = (
        <>
          <SeriesPicker id="tile-x" label="First series" series={series} value={draft.x} onChange={(s) => set({ x: s.ref })} />
          <SeriesPicker id="tile-y" label="Second series" series={series} value={draft.y} onChange={(s) => set({ y: s.ref })} allowed={(s) => !sameRef(s.ref, draft.x)} />
          <Field label="Pair" htmlFor="tile-lag">
            <Select id="tile-lag" value={String(draft.lag_days ?? 0)} onChange={(e) => set({ lag_days: Number(e.target.value) as 0 | 1 })}>
              <option value="0">{HubCopy.lagSameDay}</option>
              <option value="1">{HubCopy.lagNextDay}</option>
            </Select>
          </Field>
        </>
      );
      break;
    case "compare": {
      const a = draft.a ?? { preset: null, start: null, end: null };
      const b = draft.b ?? { preset: null, start: null, end: null };
      body = (
        <>
          {refList(draft.refs ?? [])}
          <Field label="Statistic" htmlFor="tile-compare-stat">
            <Select id="tile-compare-stat" value={draft.stat ?? "mean"} onChange={(e) => set({ stat: e.target.value as StatKind })}>
              {(Object.keys(STAT_LABELS) as StatKind[])
                .filter((k) => k !== "latest")
                .map((k) => (
                  <option key={k} value={k} disabled={k === "in_range_pct" && (draft.refs ?? []).some((r) => r.domain !== "measurement")}>
                    {STAT_LABELS[k]}
                  </option>
                ))}
            </Select>
          </Field>
          <Field label="Compare" htmlFor="tile-mode">
            <Select id="tile-mode" value={draft.mode ?? "previous_period"} onChange={(e) => set({ mode: e.target.value as TileDraft["mode"] })}>
              <option value="previous_period">{HubCopy.modePreviousPeriod}</option>
              <option value="custom">{HubCopy.modeCustom}</option>
              <option value="regimen_change">{HubCopy.modeRegimenChange}</option>
            </Select>
          </Field>
          {draft.mode === "custom" && (
            <div className="grid grid-cols-2 gap-2">
              <Field label={`${HubCopy.before} — from`} htmlFor="tile-a-start">
                <Input id="tile-a-start" type="date" value={a.start ?? ""} onChange={(e) => set({ a: partialRange(e.target.value, a.end ?? "") })} />
              </Field>
              <Field label={`${HubCopy.before} — to`} htmlFor="tile-a-end">
                <Input id="tile-a-end" type="date" value={a.end ?? ""} onChange={(e) => set({ a: partialRange(a.start ?? "", e.target.value) })} />
              </Field>
              <Field label={`${HubCopy.after} — from`} htmlFor="tile-b-start">
                <Input id="tile-b-start" type="date" value={b.start ?? ""} onChange={(e) => set({ b: partialRange(e.target.value, b.end ?? "") })} />
              </Field>
              <Field label={`${HubCopy.after} — to`} htmlFor="tile-b-end">
                <Input id="tile-b-end" type="date" value={b.end ?? ""} onChange={(e) => set({ b: partialRange(b.start ?? "", e.target.value) })} />
              </Field>
            </div>
          )}
          {draft.mode === "regimen_change" && (
            <>
              <Field label="Medication or supplement" htmlFor="tile-anchor">
                <Select id="tile-anchor" value={draft.supplement_id ?? ""} onChange={(e) => set({ supplement_id: e.target.value || null })}>
                  <option value="" disabled>
                    Choose…
                  </option>
                  {ofDomain("supplement").map((o) => (
                    <option key={o.key} value={o.key}>
                      {o.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Around when it" htmlFor="tile-edge">
                <Select id="tile-edge" value={draft.edge ?? ""} onChange={(e) => set({ edge: (e.target.value || null) as TileDraft["edge"] })}>
                  <option value="" disabled>
                    Choose…
                  </option>
                  <option value="start">Started</option>
                  <option value="stop">Stopped</option>
                </Select>
              </Field>
              <Field label="Days on each side" htmlFor="tile-days" hint="Between 7 and 365.">
                <Input id="tile-days" type="number" min={7} max={365} value={draft.days ?? 30} onChange={(e) => set({ days: Number(e.target.value) })} />
              </Field>
            </>
          )}
        </>
      );
      break;
    }
    case "triggers":
      body = (
        <Field label="Condition pack" htmlFor="tile-pack">
          <Select id="tile-pack" value={draft.pack ?? ""} onChange={(e) => set({ pack: e.target.value })}>
            <option value="" disabled>
              Choose…
            </option>
            {packs.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </Select>
        </Field>
      );
      break;
    case "episodes":
      body = <Checklist legend="Episode kinds" hint="Leave all unticked to show every kind." options={ofDomain("episode")} value={draft.kinds ?? []} onChange={(v) => set({ kinds: v })} />;
      break;
    case "assessment":
      body = (
        <SeriesPicker
          id="tile-questionnaire"
          label="Questionnaire"
          series={series.filter((s) => s.ref.domain === "assessment")}
          value={draft.questionnaire_key ? { domain: "assessment", key: draft.questionnaire_key } : null}
          onChange={(s) => set({ questionnaire_key: s.ref.key, ...titled(s.label) })}
        />
      );
      break;
    case "screening":
      body = (
        <Checklist legend="Checks" options={SCREENINGS.map((d) => ({ key: d.key, label: d.label }))} value={draft.keys ?? []} onChange={(v) => set({ keys: v })} />
      );
      break;
    default:
      body = <p className="text-sm text-muted-foreground">{HubCopy.panelSettings}</p>;
  }

  return (
    <div className="space-y-4">
      {body}
      <Field label="Title" htmlFor="tile-title" hint="Optional — defaults to what the tile shows.">
        <Input id="tile-title" value={draft.title ?? ""} maxLength={120} onChange={(e) => set({ title: e.target.value, _titleTouched: e.target.value.trim() !== "" })} />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={HubCopy.size} htmlFor="tile-size">
          <Select
            id="tile-size"
            value={sizeKey(draft.width ?? "half", draft.height ?? "short")}
            onChange={(e) => {
              const o = SIZE_OPTIONS.find((x) => sizeKey(x.width, x.height) === e.target.value);
              if (o) set({ width: o.width, height: o.height });
            }}
          >
            {SIZE_OPTIONS.map((o) => (
              <option key={sizeKey(o.width, o.height)} value={sizeKey(o.width, o.height)}>
                {o.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Window" htmlFor="tile-window" hint={`Choose a period to give this tile its "${HubCopy.ownWindow}".`}>
          <Select
            id="tile-window"
            value={draft.window?.preset ?? ""}
            onChange={(e) => set({ window: e.target.value ? { preset: e.target.value as WindowPresetKey, start: null, end: null } : null })}
          >
            <option value="">Hub window</option>
            {HUB_WINDOW_PRESETS.map((p) => (
              <option key={p.key} value={p.key}>
                {TIME_RANGE_PRESETS.find((t) => t.key === p.key)?.label ?? p.key}
              </option>
            ))}
          </Select>
        </Field>
      </div>
    </div>
  );
}
