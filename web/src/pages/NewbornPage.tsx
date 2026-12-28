import { GuardedDialog } from "@/components/LeaveFormDialog";
import { useAuth } from "@/providers/AuthProvider";
import { FormWriteError } from "@/components/FormWriteError";
import { useFormWrite, type FormWriteHandle, type WriteSnapshot } from "@/lib/useFormWrite";
import { DecimalInput } from "@/components/DecimalInput";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Baby, CircleStop, DropletsIcon, Milk, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Button } from "@/components/ui/button";
import {
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api, sessionEpoch } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation } from "@/components/HistoryContinuation";
import { useMemberRoute } from "@/lib/memberRoute";
import {
  DIAPER_LABEL,
  feedGapLabel,
  minutesSinceLastFeed,
  newbornDayKey,
  newbornDaySummary,
  newbornEntryLine,
  type NewbornLogItem,
} from "@/lib/newborn";
import { parseNumber, formatDate, formatDateTime } from "@/lib/utils";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Newborn care log — feeds, pumping, nappies. The highest-frequency logging a
 * family does, so the page is built around one-tap quick actions. Details
 * (side, volume, nappy type) are Tier-1; day totals + the gap-since-last-feed
 * are computed client-side over the decrypted list (TWIN: lib/newborn.ts ↔
 * Android ui/NewbornScreen.kt).
 */
export function NewbornPage() {
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const selfId = members.data?.find((m) => m.is_self)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember } = useMemberRoute({ basePath: "/newborn", selfId });

  const logsKey = ["newborn", familyId, activeMember];
  const readLogs = (page: Parameters<typeof api.listNewbornLogs>[2]) => api.listNewbornLogs(familyId, { member_id: activeMember }, page);
  const logs = useQuery({
    queryKey: logsKey,
    queryFn: ({ signal }) => historyWindow(readLogs, signal),
    enabled: !!familyId && !!activeMember,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["newborn", familyId] });
  const quickErrorId = useId();
  const [bottleOpen, setBottleOpen] = useState(false);
  const bottleErrorId = useId();
  const owner = { epoch: sessionEpoch(), userId: useAuth().user?.id ?? "", familyId: familyId ?? "", subjectId: activeMember, endpoint: "newborn-logs" };
  const quick = useFormWrite({
    owner,
    send: async ({ owner, body, key }: WriteSnapshot<Parameters<typeof api.createNewbornLog>[1]>) => ({ outcome: "confirmed" as const, result: await api.createNewbornLog(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => void invalidate(),
  });
  // The bottle dialog is its own attempt: a failed one-tap entry must never be what its Retry sends.
  const bottle = useFormWrite({
    owner,
    send: async ({ owner, body, key }: WriteSnapshot<Parameters<typeof api.createNewbornLog>[1]>) => ({ outcome: "confirmed" as const, result: await api.createNewbornLog(owner.familyId, body, { idempotencyKey: key }) }),
    onAcknowledged: () => { setBottleOpen(false); void invalidate(); },
  });

  function submitLog(write: typeof quick, body: Record<string, unknown>) {
    const capturedBody = (() => { 
      return { member_id: activeMember, ...body };
    })();
    write.correct(capturedBody);
    void write.submit(capturedBody);
  }
  const submitQuick = (body: Record<string, unknown>) => submitLog(quick, body);
  const finish = useMutation({
    mutationFn: (id: string) =>
      api.updateNewbornLog(familyId, id, { ended_at: new Date().toISOString() }),
    onSuccess: invalidate,
    onError: () => toast.error("Could not stop the timer."),
  });
  const del = useMutation({
    mutationFn: (id: string) => api.deleteNewbornLog(familyId, id),
    onSuccess: invalidate,
    onError: () => toast.error("Could not remove the entry."),
  });

  if (!activeUnit) return <LoadingScreen />;

  const person = members.data?.find((m) => m.id === activeMember);
  const all = logs.data?.items ?? [];
  const running = all.filter((e) => !e.ended_at && (e.kind === "nursing" || e.kind === "pump"));
  const now = new Date();
  const todayKey = newbornDayKey(now.toISOString());
  const today = all.filter((e) => newbornDayKey(e.started_at) === todayKey);
  const summary = newbornDaySummary(today);
  const gap = minutesSinceLastFeed(all, now);

  // Last 7 day groups, newest first (the list endpoint is already newest-first).
  const byDay = new Map<string, NewbornLogItem[]>();
  for (const e of all) {
    const key = newbornDayKey(e.started_at);
    byDay.set(key, [...(byDay.get(key) ?? []), e]);
  }
  const days = [...byDay.entries()].slice(0, 7);

  return (
    <div className="">
      <PageHeader
        title="Newborn log"
        description={
          person ? `Feeds, pumping and nappies for ${person.display_name}.` : "Feeds, pumping and nappies."
        }
      />

      {logs.isLoading ? (
        <PageSkeleton kind="list" rows={5} />
      ) : (
        <div className="space-y-4">
          <WriteGate>
            <SectionCard label="Quick log">
              <fieldset disabled={quick.editsLocked} aria-describedby={quickErrorId} className="flex flex-wrap gap-2 py-2">
                <Button
                  variant="outline"
                  onClick={() =>
                    submitQuick({
                      kind: "nursing",
                      started_at: new Date().toISOString(),
                      side: "left",
                    })
                  }
                >
                  <Baby /> Nurse · left
                </Button>
                <Button
                  variant="outline"
                  onClick={() =>
                    submitQuick({
                      kind: "nursing",
                      started_at: new Date().toISOString(),
                      side: "right",
                    })
                  }
                >
                  <Baby /> Nurse · right
                </Button>
                <BottleDialog
                  key={activeMember}
                  memberName={person?.display_name}
                  open={bottleOpen}
                  onOpenChange={setBottleOpen}
                  write={bottle}
                  onLog={(volume, kind, at) =>
                    // A logged volume means the feed/session already happened — closed interval.
                    submitLog(bottle, {
                      kind,
                      started_at: at,
                      ended_at: at,
                      volume_ml: volume,
                    })
                  }
                />
                {(["wet", "dirty", "both"] as const).map((d) => (
                  <Button
                    key={d}
                    variant="outline"
                    onClick={() =>
                      submitQuick({
                        kind: "diaper",
                        started_at: new Date().toISOString(),
                        ended_at: new Date().toISOString(),
                        diaper: d,
                      })
                    }
                  >
                    <DropletsIcon /> Nappy · {DIAPER_LABEL[d].toLowerCase()}
                  </Button>
                ))}
              </fieldset>
              <FormWriteError id={quickErrorId} nothingToCorrect write={quick} onRetry={quick.retry} onStartNewAfterReview={quick.startNewAfterReview} />
              {/* While the bottle dialog is open it shows its own failure. */}
              {!bottleOpen && <FormWriteError id={bottleErrorId} write={bottle} onRetry={bottle.retry} onStartNewAfterReview={bottle.startNewAfterReview} />}

              {running.map((e) => (
                <div
                  key={e.id}
                  className="mt-1 flex items-center justify-between rounded-lg bg-accent px-3 py-2"
                >
                  <span className="text-sm font-medium text-ink-1">
                    {newbornEntryLine(e)} — started {formatDateTime(e.started_at)}
                  </span>
                  <Button size="sm" onClick={() => finish.mutate(e.id)} disabled={finish.isPending}>
                    <CircleStop /> Finish
                  </Button>
                </div>
              ))}
            </SectionCard>
          </WriteGate>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <StatTile label="Since last feed" value={gap === null ? "—" : feedGapLabel(gap)} />
            <StatTile label="Feeds today" value={`${summary.feeds}`} />
            <StatTile
              label="Bottle today"
              value={summary.bottleMl ? `${summary.bottleMl} ml` : "—"}
            />
            <StatTile
              label="Nursing today"
              value={summary.nursingMinutes ? `${summary.nursingMinutes} m` : "—"}
            />
            <StatTile label="Nappies today" value={`${summary.diapers}`} />
          </div>

          {all.length === 0 ? (
            <BlurredPreview
              icon={<Milk />}
              title="Nothing logged yet"
              description="Use the quick-log buttons — a nursing tap starts a timer you finish when done; bottles and nappies log in one tap."
              sample="list"
            />
          ) : (
            days.map(([day, entries]) => {
              const daySummary = newbornDaySummary(entries);
              return (
                <SectionCard
                  key={day}
                  label={day === todayKey ? "Today" : formatDate(day)}
                  action={
                    <span className="text-xs text-muted-foreground">{`${daySummary.feeds} feeds · ${daySummary.diapers} nappies`}</span>
                  }
                >
                  <DividedList>
                    {entries.map((e) => (
                      <div key={e.id} className="flex items-center gap-3 py-2">
                        <div className="min-w-0 flex-1">
                          <p className="text-sm text-ink-1">{newbornEntryLine(e)}</p>
                          <p className="text-xs text-muted-foreground">
                            {formatDateTime(e.started_at)}
                            {e.notes ? ` — ${e.notes}` : ""}
                          </p>
                        </div>
                        <WriteGate>
                          <Button
                            variant="ghost"
                            size="icon"
                            aria-label="Remove entry"
                            onClick={() => del.mutate(e.id)}
                          >
                            <Trash2 />
                          </Button>
                        </WriteGate>
                      </div>
                    ))}
                  </DividedList>
                </SectionCard>
              );
            })
          )}
          <HistoryContinuation queryKey={logsKey} history={logs.data} read={readLogs} />
        </div>
      )}
    </div>
  );
}

function StatTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl border border-border bg-card px-3 py-2.5">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
        {label}
      </p>
      <p className="mt-0.5 text-lg font-semibold text-ink-1">{value}</p>
    </div>
  );
}

/** Stays open, with what was typed, until the entry is confirmed as saved. */
function BottleDialog({
  memberName,
  open,
  onOpenChange,
  write,
  onLog,
}: {
  memberName?: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  write: Pick<FormWriteHandle<unknown, unknown>, "phase" | "snapshot" | "error" | "busy" | "canRetry" | "failureRevision" | "editsLocked" | "retry" | "startNewAfterReview">;
  onLog: (volumeMl: number, kind: "bottle" | "pump", at: string) => void;
}) {
  const errorId = useId();
  const [volume, setVolume] = useState("");
  const [kind, setKind] = useState<"bottle" | "pump">("bottle");
  const volumeValue = parseNumber(volume);
  const valid = volumeValue != null && volumeValue > 0;
  // When the feed was first logged: a corrected second try records the same moment.
  const loggedAt = useRef<string | null>(null);
  useEffect(() => {
    if (write.phase !== "confirmed") return;
    setVolume("");
    loggedAt.current = null;
  }, [write.phase]);
  return (
    <GuardedDialog open={open} unresolved={write.snapshot !== null} onOpenChange={(next) => {
      loggedAt.current = null; // A retry resends its own captured body; anything else is a new feed.
      onOpenChange(next);
    }}>
      <DialogTrigger asChild>
        <Button variant="outline">
          <Milk /> Bottle / pump
        </Button>
      </DialogTrigger>
      <DialogContent>
        <form
          aria-describedby={errorId}
          onSubmit={(e) => {
            e.preventDefault();
            if (!valid || write.editsLocked) return;
            loggedAt.current ??= new Date().toISOString();
            onLog(volumeValue!, kind, loggedAt.current);
          }}
        >
          <DialogHeader>
            <DialogTitle>Log a bottle or pumping session</DialogTitle>
            <DialogDescription>
              {memberName ? `For ${memberName}. ` : ""}Volume in millilitres.
            </DialogDescription>
          </DialogHeader>
          <fieldset disabled={write.editsLocked} className="mt-4 space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <Field label="What" htmlFor="nb-kind">
                <Select
                  id="nb-kind"
                  value={kind}
                  onChange={(e) => setKind(e.target.value as "bottle" | "pump")}
                >
                  <option value="bottle">Bottle feed</option>
                  <option value="pump">Pumping</option>
                </Select>
              </Field>
              <DecimalInput label="Volume (ml)" id="nb-volume" value={volume} onChange={(raw) => setVolume(raw)} error={volume.trim() && !valid ? "Enter a positive volume." : undefined} required />
            </div>
            <Button type="submit" className="w-full" disabled={!valid}>
              Log
            </Button>
          </fieldset>
          {write.error && (
            <div className="mt-3">
              <FormWriteError id={errorId} write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
            </div>
          )}
        </form>
      </DialogContent>
    </GuardedDialog>
  );
}
