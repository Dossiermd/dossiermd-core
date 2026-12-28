import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite } from "@/lib/useFormWrite";
import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Zap } from "lucide-react";
import { type ReactNode, useId, useMemo, useState } from "react";
import { toast } from "sonner";
import { EpisodeDetailDialog } from "@/components/EpisodeDetailDialog";
import { MeasurementChart } from "@/components/MeasurementChart";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Combobox } from "@/components/ui/combobox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton, Spinner } from "@/components/ui/feedback";
import { Input, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, ListRow, SectionCard, Segmented } from "@/components/ui/section";
import { measurementForComputation } from "@/lib/units";
import { deleteFailure, deleteLanded } from "@/lib/deleteFailure";
import { api, sessionEpoch } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation, HistoryTotalsUnavailable } from "@/components/HistoryContinuation";
import { correlationLabel, dailySeriesMap } from "@/lib/analytics";
import {
  AURA_KINDS,
  type DurationUnit,
  EPISODE_DURATION_PRESETS,
  EPISODE_KINDS,
  type EpisodeDraft,
  type EpisodeItem,
  type TriggerFactor,
  episodeChanges,
  episodeDraft,
  episodeDuration,
  episodeDurationError,
  episodeKindLabel,
  episodeKindValue,
  episodeMinutes,
  episodeMonthLabel,
  episodeMonthsSpoken,
  episodesPerMonth,
  episodeTriggerCorrelations,
  episodeWindow,
  keepsEpisodeLength,
  severityWord,
} from "@/lib/episodes";
import { isCumulativeMetric, measurementSeriesKey, seriesLabel } from "@/lib/schedule";
import { useMemberRoute } from "@/lib/memberRoute";
import { measurementContains, measurementFetchBounds } from "@/lib/timeRange";
import type { Measurement } from "@/lib/types";
import { addDaysIso, cn, effectiveTimeZone, formatDateTime, today, zonedHhmm } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

const NO_SLEEP: never[] = [];

/**
 * Episode / flare diary — bounded symptom events (a migraine attack, an asthma
 * flare, a hypo), and one-off bouts of ordinary illness (a week of flu, a stomach
 * bug): started, lasted, how bad, resolved. The kind is encrypted (never Tier-0),
 * so every per-kind view here filters client-side over the decrypted list.
 * Severity trends reuse the shared chart.
 */
export function EpisodesPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [kindFilter, setKindFilter] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [editing, setEditing] = useState<EpisodeItem | null>(null);
  const [confirm, setConfirm] = useState<EpisodeItem | null>(null);
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/episodes", selfId });

  const episodesKey = ["episodes", familyId, activeMember];
  const readEpisodes = (page: Parameters<typeof api.listEpisodes>[2]) => api.listEpisodes(familyId, { member_id: activeMember }, page);
  const episodes = useQuery({
    queryKey: episodesKey,
    queryFn: ({ signal }) => historyWindow(readEpisodes, signal),
    enabled: !!familyId && !!activeMember,
  });
  // Factors for the local "what precedes my episodes?" analysis.
  const sleep = useQuery({
    queryKey: ["sleep", familyId, activeMember],
    queryFn: () => api.listSleep(familyId, activeMember),
    enabled: !!familyId && !!activeMember,
  });
  const zone = effectiveTimeZone();
  const accountDate = today();
  const factorWindow = useMemo(() => measurementFetchBounds({
    preset: "custom", start: addDaysIso(accountDate, -90), end: accountDate,
  }, zone), [accountDate, zone]);
  const factorReadings = useQuery({
    queryKey: ["measurements", familyId, activeMember, "episode-factors", factorWindow.start, factorWindow.end, factorWindow.tz],
    queryFn: () => api.listMeasurements(familyId, { member_id: activeMember, start: factorWindow.start, end: factorWindow.end, tz: factorWindow.tz }),
    enabled: !!familyId && !!activeMember,
  });
  const recentReadings = useMemo(
    () => (factorReadings.data ?? []).filter(m => measurementContains(Date.parse(m.measured_at), factorWindow)),
    [factorReadings.data, factorWindow],
  );

  const episodesChanged = () => {
    void qc.invalidateQueries({ queryKey: ["episodes", familyId] });
    void qc.invalidateQueries({ queryKey: ["trigger-analysis", familyId] });
  };
  const del = useMutation({
    mutationFn: (id: string) => api.deleteEpisode(familyId, id),
    onSuccess: () => {
      setConfirm(null);
      toast.success("Episode removed");
    },
    onSettled: (_done, error) => { if (deleteLanded(error)) episodesChanged(); },
  });
  const endNow = useMutation({
    mutationFn: (id: string) =>
      api.updateEpisode(familyId, id, { ended_at: new Date().toISOString() }),
    onSuccess: episodesChanged,
    onError: () => toast.error("Could not end episode."),
  });

  if (!activeUnit) return <LoadingScreen />;

  const person = members.data?.find((m) => m.id === activeMember);
  const all = episodes.data?.items ?? [];
  // Counts and patterns need the whole diary: never computed from a prefix.
  const complete = episodes.data?.complete ?? false;
  const opened = all.find((e) => e.id === openId);
  const kinds = [...new Set(all.map((e) => e.kind))];
  const shown = kindFilter ? all.filter((e) => e.kind === kindFilter) : all;
  const ongoing = shown.filter((e) => !e.ended_at);
  const past = shown.filter((e) => e.ended_at);

  // Severity over time for the filtered kind (or all kinds) — the shared chart.
  const chartData: Measurement[] = shown
    .filter((e) => e.severity != null)
    .map((e) => ({
      id: e.id,
      member_id: e.member_id,
      metric_type: "other" as Measurement["metric_type"],
      unit: "",
      measured_at: e.started_at,
      value: e.severity as number,
      value2: null,
      notes: null,
      source: "manual" as Measurement["source"],
      source_id: null,
      source_label: null,
      custom_metric: kindFilter ? episodeKindLabel(kindFilter) : "Severity",
    }))
    .sort((a, b) => a.measured_at.localeCompare(b.measured_at));

  const monthly = episodesPerMonth(shown);

  return (
    <div className="">
      <PageHeader
        title="Episodes"
        description="A diary of flares and attacks — a migraine, an asthma flare, a hypo — and of one-off illnesses: a bout of flu, a stomach bug. Log each one as it happens: when it started, how long it lasted, and how bad it was. The more you log, the better the pattern-finder on each condition hub can spot what tends to precede your attacks."
        actions={
          person ? (
            <WriteGate>
              <LogEpisode familyId={familyId} memberId={person.id} />
            </WriteGate>
          ) : undefined
        }
      />

      {episodes.isLoading ? (
        <PageSkeleton kind="list" rows={5} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<Zap />}
          title="No episodes logged"
          description="Track bounded events — a migraine attack, an asthma flare, a hypo, a week of flu: when it started, how long it lasted, how bad it was."
          sample="list"
          action={
            person ? (
              <WriteGate>
                <LogEpisode familyId={familyId} memberId={person.id} />
              </WriteGate>
            ) : undefined
          }
        />
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setKindFilter("")}
              aria-pressed={kindFilter === ""}
              className={cn(
                "rounded-full px-3 py-1 text-xs font-semibold transition-colors",
                kindFilter === ""
                  ? "bg-accent text-primary"
                  : "border border-border bg-card text-muted-foreground hover:bg-muted",
              )}
            >
              All
            </button>
            {kinds.map((k) => (
              <button
                key={k}
                type="button"
                onClick={() => setKindFilter(kindFilter === k ? "" : k)}
                aria-pressed={kindFilter === k}
                className={cn(
                  "rounded-full px-3 py-1 text-xs font-semibold transition-colors",
                  kindFilter === k
                    ? "bg-accent text-primary"
                    : "border border-border bg-card text-muted-foreground hover:bg-muted",
                )}
              >
                {episodeKindLabel(k)}
              </button>
            ))}
          </div>

          {ongoing.length > 0 && (
            <SectionCard label="Ongoing">
              <DividedList>
                {ongoing.map((e) => (
                  <div key={e.id} className="flex items-center gap-3">
                    <ListRow
                      className="min-w-0 flex-1"
                      onClick={() => setOpenId(e.id)}
                      title={episodeKindLabel(e.kind)}
                      subtitle={[
                        `started ${formatDateTime(e.started_at)}`,
                        e.severity != null ? `severity ${e.severity}/10` : null,
                        e.notes,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    />
                    <WriteGate>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={endNow.isPending}
                        onClick={() => endNow.mutate(e.id)}
                      >
                        End now
                      </Button>
                    </WriteGate>
                  </div>
                ))}
              </DividedList>
            </SectionCard>
          )}

          {chartData.length > 1 && (
            <SectionCard label="Severity over time">
              <MeasurementChart
        spokenTrend
                data={chartData}
                yLabel="Severity (0–10)"
                refLow={null}
                refHigh={null}
              />
            </SectionCard>
          )}

          <SectionCard label="Frequency (last 6 months)">
            {!complete ? <HistoryTotalsUnavailable /> : <>
            <p className="mb-2 text-xs text-muted-foreground" aria-hidden>Episodes per month</p>
            <div className="flex items-end gap-2" aria-hidden>
              {monthly.map((m) => {
                const max = Math.max(1, ...monthly.map((x) => x.count));
                return (
                  <div key={m.month} className="flex flex-1 flex-col items-center gap-1">
                    <span className="text-xs font-semibold tabular-nums">{m.count}</span>
                    <div
                      className="w-full rounded-t bg-primary/70"
                      style={{ height: `${(m.count / max) * 64 + 2}px` }}
                    />
                    <span className="text-[10px] text-muted-foreground">{episodeMonthLabel(m.month)}</span>
                  </div>
                );
              })}
            </div>
            <p className="sr-only">
              Episodes per month: {episodeMonthsSpoken(monthly)}
            </p>
            </>}
          </SectionCard>

          {complete && (
            <EpisodeTriggersCard
              episodes={shown}
              sleepEntries={sleep.data ?? NO_SLEEP}
              readings={recentReadings}
            />
          )}

          {past.length > 0 && (
            <SectionCard label="History">
              <DividedList>
                {past.map((e) => (
                  <ListRow
                    key={e.id}
                    onClick={() => setOpenId(e.id)}
                    title={`${episodeKindLabel(e.kind)}${e.severity != null ? ` · ${e.severity}/10` : ""}`}
                    subtitle={[
                      formatDateTime(e.started_at),
                      episodeDuration(e),
                      e.fields?.aura === "yes" ? "aura" : null,
                      e.notes,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  />
                ))}
              </DividedList>
            </SectionCard>
          )}
          <HistoryContinuation queryKey={episodesKey} history={episodes.data} read={readEpisodes} />
        </div>
      )}

      {opened && (
        <EpisodeDetailDialog
          key={opened.id}
          episode={opened}
          familyId={familyId}
          personName={person?.display_name ?? ""}
          onOpenChange={(o) => { if (!o) setOpenId(null); }}
          onEdit={() => { setOpenId(null); setEditing(opened); }}
          onDelete={() => { setOpenId(null); setConfirm(opened); }}
        />
      )}
      {editing && (
        <EpisodeFormDialog
          key={editing.id}
          familyId={familyId}
          memberId={editing.member_id}
          episode={editing}
          open
          onOpenChange={(o) => { if (!o) setEditing(null); }}
        />
      )}

      <ConfirmDialog
        open={!!confirm}
        onOpenChange={(o) => { if (!o) { setConfirm(null); del.reset(); } }}
        error={deleteFailure(del.error, "Could not delete the episode. Try again.")}
        destructive
        title={confirm ? `Delete this ${episodeKindLabel(confirm.kind).toLowerCase()}?` : ""}
        description="This removes the episode from the diary. This can't be undone."
        confirmLabel="Delete"
        loading={del.isPending}
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
        }}
      />
    </div>
  );
}

/**
 * "What tends to come before these?" — prior-day factors (last night's sleep, the
 * previous day's readings) correlated against next-day episode occurrence. Computed
 * locally over decrypted data (zero egress), gated on n ≥ 8 days + ≥ 3 episodes, and
 * framed honestly: correlation is not cause.
 */
function EpisodeTriggersCard({
  episodes,
  sleepEntries,
  readings,
}: {
  episodes: EpisodeItem[];
  sleepEntries: { night_of: string; duration_min: number | null }[];
  readings: import("@/lib/types").Measurement[];
}) {
  const zone = effectiveTimeZone();
  // Opening or editing an episode renders the page again; the readings can be tens of thousands.
  const factors = useMemo(() => {
    const factors: TriggerFactor[] = [];

    const sleepByDay = new Map<string, number>();
    for (const e of sleepEntries) {
      if (e.duration_min != null) sleepByDay.set(e.night_of, e.duration_min / 60);
    }
    if (sleepByDay.size) factors.push({ label: "Short/long sleep the night before", byDay: sleepByDay });

    const bySeries = new Map<string, typeof readings>();
    for (const m of readings) {
      const key = m.metric_type === "other" ? JSON.stringify([measurementSeriesKey(m), m.unit ?? ""]) : measurementSeriesKey(m);
      if (!bySeries.has(key)) bySeries.set(key, []);
      bySeries.get(key)!.push(m);
    }
    for (const series of bySeries.values()) {
      const key = measurementSeriesKey(series[0]);
      const unitLabel = series[0].metric_type === "other" ? ` (${series[0].unit || "unitless"})` : "";
      const cumulative = isCumulativeMetric(series[0].metric_type, series[0].custom_metric);
      factors.push({
        label: `${seriesLabel(key)}${unitLabel} the day before`,
        byDay: dailySeriesMap(series, cumulative, zone),
      });
    }
    return factors;
  }, [sleepEntries, readings, zone]);

  const correlations = episodeTriggerCorrelations(episodes, factors).slice(0, 3);
  const excluded = readings.filter((m) => !measurementForComputation(m)).length;
  if (correlations.length === 0 && excluded === 0) return null;

  return (
    <SectionCard label="Patterns (experimental)">
      {correlations.length === 0 && <p>Measurement patterns unavailable.</p>}
      {excluded > 0 && <p className="mb-2 text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
      <DividedList>
        {correlations.map((c) => (
          <ListRow
            key={c.label}
            title={c.label}
            subtitle={`${correlationLabel(c.r)} ${c.r > 0 ? "positive" : "negative"} association (r = ${c.r.toFixed(2)}) · ${c.n} days observed · ${c.episodeDays} episode days`}
          />
        ))}
      </DividedList>
      <p className="mt-2 text-[11px] text-muted-foreground">
        Computed on this device over your own data — nothing leaves your record. Correlation is
        not cause; treat these as questions to explore with a clinician, not answers.
      </p>
    </SectionCard>
  );
}

/** A new episode opens on now, in the account's zone: episodes are logged in the moment. */
const newDraft = (): EpisodeDraft => ({
  kind: "", date: today(), time: zonedHhmm(new Date().toISOString()), ongoing: false,
  duration: "", unit: "minutes", severity: null, notes: "", aura: false,
});

function LogEpisode({ familyId, memberId }: { familyId: string; memberId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <EpisodeFormDialog familyId={familyId} memberId={memberId} open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button>
          <Zap /> Log episode
        </Button>
      </DialogTrigger>
    </EpisodeFormDialog>
  );
}

/** The one form that logs an episode and, given `episode`, edits it. */
function EpisodeFormDialog({ familyId, memberId, episode, open, onOpenChange, children }: {
  familyId: string;
  memberId: string;
  episode?: EpisodeItem;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children?: ReactNode;
}) {
  const qc = useQueryClient();
  // The episode as it was opened: a live refresh underneath never moves what "changed" means.
  const [original] = useState(episode);
  const originalKind = original ? episodeKindLabel(original.kind) : "";
  const [draft, setDraft] = useState<EpisodeDraft>(() => (original ? episodeDraft(original) : newDraft()));
  const [kindText, setKindText] = useState(originalKind);
  const set = (change: Partial<EpisodeDraft>) => setDraft((d) => ({ ...d, ...change }));

  const reset = () => { setDraft(newDraft()); setKindText(""); };

  // The whole list on focus; it narrows as the person types.
  const typed = kindText.trim().toLowerCase();
  // The exact name first: "flu" is also part of "Hot flush", and Enter picks the first.
  const isExact = (k: { label: string }) => k.label.toLowerCase() === typed;
  const kindItems = [...EPISODE_KINDS.filter(isExact), ...EPISODE_KINDS.filter((k) => !isExact(k) && k.label.toLowerCase().includes(typed))]
    .map((k) => ({ label: k.label }));
  const kind = original && kindText === originalKind ? original.kind : episodeKindValue(kindText);
  const minutes = episodeMinutes(draft.duration, draft.unit);
  const lengthKept = !!original && keepsEpisodeLength(original, draft);

  const saveErrorId = useId();
  type Body = Parameters<typeof api.createEpisode>[1] | Record<string, unknown>;
  const save = useFormWrite<Body, EpisodeItem>({
    owner: {
      epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId, subjectId: memberId,
      endpoint: original ? `episodes/${original.id}` : "episodes",
    },
    send: async ({ owner, body, key }) => ({
      outcome: "confirmed",
      result: original
        ? await api.updateEpisode(owner.familyId, original.id, body as Record<string, unknown>)
        : await api.createEpisode(owner.familyId, body as Parameters<typeof api.createEpisode>[1], { idempotencyKey: key }),
    }),
    onAcknowledged: () => {
      qc.invalidateQueries({ queryKey: ["episodes", familyId] });
      qc.invalidateQueries({ queryKey: ["trigger-analysis", familyId] });
      toast.success(original ? "Episode updated" : "Episode logged");
      onOpenChange(false);
      if (!original) reset();
    },
  });

  function submitSave() {
    let body: Body;
    if (original) {
      body = episodeChanges(original, { ...draft, kind });
      if (Object.keys(body).length === 0) return onOpenChange(false);
    } else {
      const { started, ended } = episodeWindow(draft.date, draft.time, draft.ongoing || minutes == null ? null : minutes / 60);
      body = {
        member_id: memberId,
        started_at: started,
        ended_at: ended,
        kind,
        severity: draft.severity,
        notes: draft.notes.trim() || null,
        fields: AURA_KINDS.has(kind) && draft.aura ? { aura: "yes" } : undefined,
      };
    }
    save.correct(body);
    void save.submit(body);
  }

  const valid = kind !== "" && draft.date !== "" && (draft.ongoing || lengthKept || minutes != null);

  return (
    <GuardedDialog
      open={open}
      writes={[save]}
      onOpenChange={(o) => {
        onOpenChange(o);
        // A new episode opens empty, at the time it is then.
        if (!original && !save.snapshot) reset();
      }}
    >
      {children}
      <DialogContent>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (valid) submitSave();
          }}
        >
          <DialogHeader>
            <DialogTitle>{original ? "Edit episode" : "Log an episode"}</DialogTitle>
            <DialogDescription>
              A bounded event — an attack or flare: when it started, how long, how bad.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={save.editsLocked} aria-describedby={saveErrorId} className="mt-4 space-y-4">
            <Field label="What kind" htmlFor="ep-kind" hint="Pick one or type your own.">
              <Combobox
                id="ep-kind"
                value={kindText}
                onChange={setKindText}
                items={kindItems}
                filter={false}
                maxResults={EPISODE_KINDS.length}
                highlightFirst={typed !== "" && kindText !== originalKind}
                placeholder="e.g. Migraine"
              />
            </Field>
            <div className="grid grid-cols-2 gap-3">
              <Field label="Date" htmlFor="ep-date">
                <Input
                  id="ep-date"
                  type="date"
                  required
                  value={draft.date}
                  onChange={(e) => set({ date: e.target.value })}
                />
              </Field>
              <Field label="Start time" htmlFor="ep-time" hint="Optional.">
                <Input
                  id="ep-time"
                  type="time"
                  value={draft.time}
                  onChange={(e) => set({ time: e.target.value })}
                />
              </Field>
            </div>
            <Field label="Severity" htmlFor="ep-severity">
              <div className="flex flex-wrap gap-1" role="group" aria-label="Severity 0 to 10">
                {Array.from({ length: 11 }, (_, i) => (
                  <button
                    key={i}
                    type="button"
                    aria-pressed={draft.severity === i}
                    onClick={() => set({ severity: draft.severity === i ? null : i })}
                    className={cn(
                      "size-7 rounded-md border text-xs font-semibold transition-colors",
                      draft.severity === i
                        ? "border-primary bg-primary/15 text-primary"
                        : "bg-card text-muted-foreground hover:bg-muted",
                    )}
                  >
                    {i}
                  </button>
                ))}
              </div>
              {draft.severity != null && (
                <p className="mt-1 text-xs text-muted-foreground">
                  {severityWord(draft.severity)}
                </p>
              )}
            </Field>
            <div className="space-y-1.5">
              <p className="text-sm font-medium leading-none">Status</p>
              <Segmented
                label="Status"
                options={[
                  { value: "ongoing", label: "Ongoing" },
                  { value: "resolved", label: "Resolved" },
                ]}
                value={draft.ongoing ? "ongoing" : "resolved"}
                onChange={(v) => set({ ongoing: v === "ongoing" })}
              />
            </div>
            {!draft.ongoing && (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  {EPISODE_DURATION_PRESETS.map((p) => {
                    const on = draft.duration === p.value && draft.unit === p.unit;
                    return (
                      <button
                        key={p.label}
                        type="button"
                        aria-pressed={on}
                        onClick={() => set({ duration: p.value, unit: p.unit })}
                        className={cn(
                          "rounded-full border px-2.5 py-1 text-xs font-medium transition-colors",
                          on ? "border-primary bg-primary/15 text-primary" : "bg-card text-muted-foreground hover:bg-muted",
                        )}
                      >
                        {p.label}
                      </button>
                    );
                  })}
                </div>
                <DecimalInput
                  label="Duration"
                  id="ep-duration"
                  className="w-24"
                  value={draft.duration}
                  onChange={(duration) => set({ duration })}
                  error={lengthKept ? undefined : episodeDurationError(draft.duration, draft.unit) ?? undefined}
                  action={
                    <Segmented<DurationUnit>
                      label="Duration unit"
                      size="sm"
                      options={[
                        { value: "minutes", label: "Minutes" },
                        { value: "hours", label: "Hours" },
                      ]}
                      value={draft.unit}
                      onChange={(unit) => set({ unit })}
                    />
                  }
                />
              </div>
            )}
            {AURA_KINDS.has(kind) && (
              <label className="flex items-center gap-2 text-sm text-muted-foreground">
                <input type="checkbox" checked={draft.aura} onChange={(e) => set({ aura: e.target.checked })} />
                Aura beforehand?
              </label>
            )}
            <Field label="Notes" htmlFor="ep-notes" hint="Optional — what happened, what helped.">
              <Textarea id="ep-notes" value={draft.notes} onChange={(e) => set({ notes: e.target.value })} />
            </Field>
            <Button type="submit" className="w-full" disabled={!valid || save.editsLocked}>
              {save.busy && <Spinner className="size-4 text-primary-foreground" />}
              {original ? "Save changes" : "Save episode"}
            </Button>
          </fieldset>
        </form>

        <FormWriteError id={saveErrorId} write={save} onRetry={save.retry} onStartNewAfterReview={save.startNewAfterReview} />
      </DialogContent>
    </GuardedDialog>
  );
}
