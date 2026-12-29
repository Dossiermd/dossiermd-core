import { useQuery } from "@tanstack/react-query";
import { Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { MeasurementChart } from "@/components/MeasurementChart";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { LoadError, Spinner } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { type EpisodeItem, episodeDuration, episodeKindLabel, episodeSurroundings, severityWord } from "@/lib/episodes";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { accountDisplayUnit } from "@/lib/schedule";
import { measurementForDisplay } from "@/lib/units";
import { formatDateTime, titleCase } from "@/lib/utils";

/**
 * One episode, opened: everything logged about it, and the home of its Edit and Delete.
 * TWIN: Android `EpisodeDetailSheet` and iOS `EpisodeDetailSheet` in their EpisodesScreen.
 */
export function EpisodeDetailDialog({ episode: e, familyId, personName, onOpenChange, onEdit, onDelete }: {
  episode: EpisodeItem;
  familyId: string;
  personName: string;
  onOpenChange: (open: boolean) => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  useFormatPreferences();
  const facts = [
    { label: "Started", value: formatDateTime(e.started_at) },
    { label: "Ended", value: e.ended_at ? formatDateTime(e.ended_at) : "Ongoing" },
    ...(e.ended_at ? [{ label: "Duration", value: episodeDuration(e) }] : []),
    ...(e.severity != null ? [{ label: "Severity", value: `${e.severity}/10 · ${severityWord(e.severity)}` }] : []),
    ...(e.fields?.aura === "yes" ? [{ label: "Aura beforehand", value: "Yes" }] : []),
    // A stored link to another entry is kept, but its id tells a person nothing.
    ...Object.entries(e.fields ?? {})
      .filter(([key, value]) => value && key !== "aura" && !key.endsWith("_id"))
      .map(([key, value]) => ({ label: titleCase(key), value })),
  ];
  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{episodeKindLabel(e.kind)}</DialogTitle>
          <DialogDescription>{personName}</DialogDescription>
        </DialogHeader>
        <dl className="mt-4 grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(140px,1fr))]">
          {facts.map((f) => (
            <div key={f.label}>
              <dt className="text-xs text-muted-foreground">{f.label}</dt>
              <dd className="mt-0.5 text-sm font-medium tabular-nums [overflow-wrap:anywhere]">{f.value}</dd>
            </div>
          ))}
        </dl>
        {e.notes && <p className="mt-4 whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">{e.notes}</p>}
        {e.kind === "hypo" && <EpisodeGlucose episode={e} familyId={familyId} />}
        <WriteGate>
          <div className="mt-5 flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={onDelete}>
              <Trash2 /> Delete episode
            </Button>
            <Button onClick={onEdit}>
              <Pencil /> Edit
            </Button>
          </div>
        </WriteGate>
      </DialogContent>
    </Dialog>
  );
}

/** The person's glucose readings around a hypo, read only when asked for. */
function EpisodeGlucose({ episode, familyId }: { episode: EpisodeItem; familyId: string }) {
  // Fixed when opened: an ongoing episode's window ends then, not a little later on every render.
  const [win, setWin] = useState<{ start: string; end: string } | null>(null);
  const readings = useQuery({
    queryKey: ["measurements", familyId, episode.member_id, "episode-glucose", win?.start, win?.end],
    queryFn: () => api.listMeasurements(familyId, {
      member_id: episode.member_id, metric_type: "blood_glucose", start: win!.start, end: win!.end, max_points: 1000,
    }),
    enabled: !!win,
  });
  if (!win) {
    return (
      <Button variant="outline" className="mt-4 h-auto whitespace-normal" onClick={() => setWin(episodeSurroundings(episode))}>
        View glucose readings around this episode
      </Button>
    );
  }
  const unit = accountDisplayUnit("blood_glucose") ?? "mmol/L";
  const shown = (readings.data ?? []).flatMap((m) => measurementForDisplay(m, unit) ?? []);
  const unreadable = (readings.data ?? []).length - shown.length;
  return (
    <section className="mt-4" aria-label="Glucose readings around this episode">
      <p className="text-sm font-medium">Glucose readings around this episode</p>
      <p className="mb-2 text-xs text-muted-foreground">{formatDateTime(win.start)} to {formatDateTime(win.end)}</p>
      {readings.isLoading ? (
        <Spinner className="size-5" />
      ) : readings.isError ? (
        <LoadError variant="inline" title="Couldn't load the glucose readings." retrying={readings.isFetching} onRetry={() => void readings.refetch()} />
      ) : shown.length === 0 && unreadable === 0 ? (
        <p className="text-sm text-muted-foreground">No glucose readings were recorded in this time.</p>
      ) : (
        <>
          {shown.length > 0 && (
            <MeasurementChart
              data={shown}
              showControls={false}
              yLabel={`Blood glucose (${unit})`}
              refLow={null}
              refHigh={null}
              domain={{ startMs: Date.parse(win.start), endMs: Date.parse(win.end) }}
            />
          )}
          {unreadable > 0 && (
            <p className="mt-1 text-xs text-muted-foreground">
              {unreadable} {unreadable === 1 ? "reading isn't" : "readings aren't"} shown: the unit needs review.
            </p>
          )}
        </>
      )}
    </section>
  );
}
