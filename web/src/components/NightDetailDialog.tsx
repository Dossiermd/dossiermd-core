import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Pencil, Trash2 } from "lucide-react";
import { useMemo } from "react";
import { Hypnogram } from "@/components/Hypnogram";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { SOURCE_LABEL } from "@/lib/labs";
import {
  fmtDuration, normalizeSleepEntry, sleepDurationLabel, sleepLegacyDurationText, inBedMinutes,
  holisticSleepQuality,
  nightWindow,
  samplesInWindow,
  timedEfficiency,
} from "@/lib/sleep";
import { measurementForComputation } from "@/lib/units";
import type { SleepEntry } from "@/lib/types";
import { cn, formatDate, formatTime } from "@/lib/utils";

const TONE: Record<string, string> = {
  restful: "text-sage",
  fair: "text-ochre",
  restless: "text-clay",
};

/**
 * One night, opened.
 *
 * `sleep_start`/`sleep_end`, `latency_min`, `nocturia` and the stage hypnogram are all stored
 * per night and were only ever averaged into the schedule card or buried inside a collapsed
 * weekly accordion — so the app computed them and then threw them away. This is where a night
 * is actually readable, and the natural home for its edit/delete actions.
 *
 * The overnight-sensor read is mounted HERE, not on the page, so opening the Sleep page never
 * pulls a night's worth of heart-rate readings for a night nobody asked to see. The archive
 * viewer's `NightDetail` is the same design, offline.
 */
export function NightDetailDialog({
  entry,
  familyId,
  onOpenChange,
  onEdit,
  onDelete,
}: {
  /** The night to show; `null` closes the dialog. */
  entry: SleepEntry | null;
  familyId: string;
  onOpenChange: (open: boolean) => void;
  onEdit: (entry: SleepEntry) => void;
  onDelete: (entry: SleepEntry) => void;
}) {
  useFormatPreferences();
  entry = entry ? normalizeSleepEntry(entry) : null;
  const win = entry ? nightWindow(entry) : null;
  // Only a wearable-recorded night is scored against overnight sensors — the same gate the
  // page uses, so a night typed in with clock times never reads as a sensor score.
  const isSensorNight = entry?.source === "device" || entry?.source === "health_app";
  const canScore = !!entry && !!win && isSensorNight;

  const hr = useQuery({
    queryKey: ["measurements", familyId, entry?.member_id, "night-hr", entry?.id],
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: entry!.member_id,
        metric_type: "heart_rate",
        start: entry!.sleep_start!,
        end: entry!.sleep_end!,
      }),
    enabled: canScore,
  });
  const spo2 = useQuery({
    queryKey: ["measurements", familyId, entry?.member_id, "night-spo2", entry?.id],
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: entry!.member_id,
        metric_type: "oxygen_saturation",
        start: entry!.sleep_start!,
        end: entry!.sleep_end!,
      }),
    enabled: canScore,
  });
  // Frame 88's Overnight row (wake-ups / resting heart rate / breaths per minute) needs
  // this specific night's own respiratory rate too, not only HR/SpO2.
  const resp = useQuery({
    queryKey: ["measurements", familyId, entry?.member_id, "night-resp", entry?.id],
    queryFn: () =>
      api.listMeasurements(familyId, {
        member_id: entry!.member_id,
        metric_type: "respiratory_rate",
        start: entry!.sleep_start!,
        end: entry!.sleep_end!,
      }),
    enabled: canScore,
  });

  const quality = useMemo(() => {
    if (!entry || !win || !canScore) return null;
    const sensors = [...(hr.data ?? []), ...(spo2.data ?? [])];
    if (sensors.length > 0 && !sensors.some((m) => measurementForComputation(m))) return null;
    return holisticSleepQuality(
      entry,
      samplesInWindow(hr.data ?? [], win),
      samplesInWindow(spo2.data ?? [], win),
    );
  }, [entry, win, canScore, hr.data, spo2.data]);
  // Average, not min — "breaths per minute" is a steady overnight rate, not a dip.
  const avgBreathsPerMin = useMemo(() => {
    if (!win) return null;
    const samples = samplesInWindow(resp.data ?? [], win);
    if (samples.length === 0) return null;
    return samples.reduce((sum, s) => sum + s.value, 0) / samples.length;
  }, [win, resp.data]);

  const sensors = [...(hr.data ?? []), ...(spo2.data ?? []), ...(resp.data ?? [])];
  const excluded = sensors.filter((m) => !measurementForComputation(m)).length;
  if (!entry) return null;

  const efficiency = timedEfficiency(entry);
  // Once this night's own sensors actually scored a resting heart rate, the dedicated
  // Overnight row below carries wake-ups, so it isn't repeated here too.
  const showOvernightVitals = quality?.hrMin != null;
  // Retain recorded observations, including zero, independently of asleep-time eligibility.
  const facts: { label: string; value: string }[] = [
    ...(entry.latency_min != null
      ? [{ label: "Time to fall asleep", value: `${entry.latency_min} min` }]
      : []),
    ...(entry.awakenings != null && !showOvernightVitals
      ? [
          {
            label: "Times you woke",
            value: `${entry.awakenings} time${entry.awakenings === 1 ? "" : "s"}`,
          },
        ]
      : []),
    ...(entry.nocturia != null
      ? [{ label: "Up to pee", value: `${entry.nocturia}×` }]
      : []),
    ...(efficiency != null
      ? [{ label: "Asleep of time in bed", value: `${Number(efficiency.toFixed(1))}%` }]
      : []),
  ];

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2">
            {formatDate(entry.night_of, {
              weekday: "long",
              month: "long",
              day: "numeric",
            })}
            {entry.source !== "manual" && (
              <Badge variant="outline" className="font-normal">
                {SOURCE_LABEL[entry.source] ?? entry.source}
              </Badge>
            )}
          </DialogTitle>
          <DialogDescription>
            {win
              ? `In bed ${formatTime(entry.sleep_start!)}–${formatTime(entry.sleep_end!)}.`
              : "Logged as a total, without clock times."}
          </DialogDescription>
        </DialogHeader>

        <div className="mt-2 flex items-baseline gap-3">
          <p className="font-serif text-[26px] font-semibold leading-none tabular-nums">
            {fmtDuration(sleepDurationLabel(entry) ? entry.duration_min : inBedMinutes(entry))}
          </p>
          {entry.quality != null && (
            <span className="text-[13px] font-medium text-muted-foreground">
              Quality {entry.quality}/5
            </span>
          )}
        </div>

        {sleepDurationLabel(entry) ? <p>{sleepDurationLabel(entry)}</p> :
          <p>Time asleep isn't known from bed and wake times alone.</p>}
        {efficiency == null && <p>Sleep efficiency unavailable — awake time wasn't measured.</p>}
        {sleepDurationLabel(entry) && entry.duration_min != null && inBedMinutes(entry) != null &&
          entry.duration_min > inBedMinutes(entry)! && <p>Recorded asleep time exceeds time in bed — excluded from calculations.</p>}
        {entry.legacy_duration_min != null && <p>{sleepLegacyDurationText(entry.legacy_duration_min)}</p>}

        {facts.length > 0 && (
          <dl className="mt-4 grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(140px,1fr))]">
            {facts.map((f) => (
              <div key={f.label}>
                <dt className="text-[11px] text-muted-foreground">{f.label}</dt>
                <dd className="mt-0.5 text-sm font-medium tabular-nums">{f.value}</dd>
              </div>
            ))}
          </dl>
        )}

        {/* Frame 88's Overnight row — wake-ups / resting heart rate / breaths per
            minute — ONLY once this night's own sensors actually scored a resting heart rate;
            otherwise the `facts` grid above already carries wake-ups/nocturia/efficiency. */}
        {showOvernightVitals && (
          <dl className="mt-4 grid grid-cols-3 gap-3 rounded-lg border border-border p-3">
            <div>
              <dt className="text-[11px] text-muted-foreground">Wake-ups</dt>
              <dd className="mt-0.5 text-sm font-medium tabular-nums">{entry.awakenings ?? 0}</dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Resting heart rate</dt>
              <dd className="mt-0.5 text-sm font-medium tabular-nums">
                {Math.round(quality!.hrMin!)} bpm
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Breaths per minute</dt>
              <dd className="mt-0.5 text-sm font-medium tabular-nums">
                {avgBreathsPerMin != null ? avgBreathsPerMin.toFixed(1) : "—"}
              </dd>
            </div>
          </dl>
        )}

        {excluded > 0 && <p className="mt-2 text-xs text-muted-foreground">{excluded} excluded from calculations — Unit needs review.</p>}
        {sensors.length > 0 && !quality && <p className="mt-2 text-xs text-muted-foreground">Sensor corroboration unavailable.</p>}
        {entry.stages && entry.stages.length > 0 && (
          <div className="mt-4">
            <Hypnogram stages={entry.stages} />
          </div>
        )}

        {quality && (
          <div className="mt-4 rounded-lg border border-border p-3">
            <div className="flex flex-wrap items-baseline gap-2">
              <p className={cn("font-serif text-[20px] font-semibold tabular-nums", TONE[quality.band])}>
                {quality.score}
                <span className="text-[12px] text-muted-foreground">/100</span>
              </p>
              <span className={cn("text-[12px] font-medium", TONE[quality.band])}>
                {quality.headline}
              </span>
              {quality.partial && (
                <Badge variant="outline" className="font-normal">
                  Partial reading
                </Badge>
              )}
            </div>
            <p className="mt-2 text-[11px] text-muted-foreground">
              From {quality.sensors.join(" · ")} during the night. A wellness estimate, not a
              diagnosis.
            </p>
            {quality.concern && (
              <p className="mt-1.5 text-[11px] font-medium text-clay">
                Blood-oxygen dipped below 90% for part of the night — worth mentioning to your
                doctor.
              </p>
            )}
          </div>
        )}

        {entry.journal && (
          <p className="mt-4 whitespace-pre-wrap text-sm">{entry.journal}</p>
        )}

        <WriteGate>
          <div className="mt-5 flex justify-end gap-2">
            <Button variant="outline" onClick={() => onDelete(entry)}>
              <Trash2 /> Delete
            </Button>
            <Button onClick={() => onEdit(entry)}>
              <Pencil /> Edit
            </Button>
          </div>
        </WriteGate>
      </DialogContent>
    </Dialog>
  );
}
