import { Badge } from "@/components/ui/badge";
import { regimenItemPath } from "@/lib/linkedItem";
import { answeredToday, doseLabel } from "@/lib/supplements";
import { useQuery } from "@tanstack/react-query";
import { Check, Minus } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useNotificationActions } from "@/components/NotificationsBell";
import { QuickDoseDialog, todayStatus } from "@/components/QuickDoseDialog";
import { SupplementReminderDialog } from "@/components/SupplementReminderDialog";
import { useQuickActionHandoff } from "@/components/QuickActions";
import { supplyToneClass } from "@/components/SupplyPanel";
import { LoadError } from "@/components/ui/feedback";
import { regimenNextDueLabel } from "@/lib/doseSchedule";
import { api } from "@/lib/api";
import { openReminder } from "@/lib/dueDose";
import { runningLowRows, todayDoses } from "@/lib/home";
import { SUPPLY_COPY } from "@/lib/supply";
import type { Member, Supplement } from "@/lib/types";
import { cn, today as todayIso } from "@/lib/utils";

/** The rows the card lists; the rest sit behind a link, so a logged dose never just vanishes. */
const MAX_LISTED = 5;

/**
 * The home's dose ring for the signed-in person: what's owed today and what's logged. Status
 * lines are QuickDoseDialog's own (`todayStatus`), and "Log a dose" opens that same dialog — one
 * dose-logging path, which counts toward adherence and satisfies the day's reminder. A dose still
 * due opens its own dialog, the one its reminder opens.
 */
export function TodayDoses({
  familyId,
  member,
  members,
  items,
  canEdit,
  failed,
  onRetry,
}: {
  familyId: string;
  member: Member;
  members: Member[];
  items: Supplement[];
  canEdit: boolean;
  /** The regimen read failed — never let that pass for "nothing to take". */
  failed: boolean;
  onRetry: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [dueItem, setDueItem] = useState<Supplement | null>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const handoff = useQuickActionHandoff();
  const day = todayIso();
  const { rows, done, due } = todayDoses(items, day);
  const low = runningLowRows(items);
  if (rows.length === 0) {
    return failed ? (
      <section aria-label="Your doses today" className="rounded-[22px] bg-card p-5">
        <LoadError
          variant="inline"
          title="Couldn't load your doses"
          description="We couldn't fetch your medications and supplements just now."
          onRetry={onRetry}
        />
      </section>
    ) : null;
  }

  const r = 40;
  const circumference = 2 * Math.PI * r;
  const fraction = due > 0 ? done / due : 0;
  const regimen = `/${rows.some((x) => x.item.kind === "medication") ? "medications" : "supplements"}/${encodeURIComponent(member.id)}`;
  // The first dose still owed gets the row with the log button; the list shows the rest.
  const next = canEdit ? rows.find((x) => x.state === "due" || x.state === "partial") : undefined;
  const nextDueText = next && !failed ? regimenNextDueLabel(next.item, answeredToday(next.item), new Date()) : null;
  const nextDose = next ? doseLabel(next.item.dose, next.item.dose_unit) : "";
  const listed = rows.filter((x) => x !== next);
  // The rows past the cap, by kind: each link opens the page that lists them. One link to
  // Medications for hidden supplements would hide them again.
  const hidden = listed.slice(MAX_LISTED);
  const more = (["medication", "supplement"] as const)
    .map((kind) => ({ kind, n: hidden.filter((x) => (x.item.kind === "medication") === (kind === "medication")).length }))
    .filter((x) => x.n > 0);

  const itemName = (item: Supplement, due: boolean, className: string) => due && canEdit
    ? <button type="button" aria-haspopup="dialog" onClick={() => setDueItem(item)} className={cn("text-left hover:underline", className)}>{item.name}</button>
    : <Link to={regimenItemPath(item)} className={cn("hover:underline", className)}>{item.name}</Link>;

  return (
    <section
      aria-labelledby="home-doses-h"
      className="flex flex-col gap-4 rounded-[22px] bg-card p-5"
    >
      <div className="flex items-baseline justify-between gap-3">
        <h2 id="home-doses-h" className="text-[11.5px] font-bold uppercase tracking-[0.12em] text-muted-foreground">
          Your doses today
        </h2>
        <Link to={regimen} className="text-[12.5px] font-semibold text-primary hover:underline">
          Regimen
        </Link>
      </div>
      <div className="flex items-center gap-5">
        {due > 0 && (
          <div className="relative size-[96px] shrink-0">
            <svg viewBox="0 0 96 96" className="size-full -rotate-90" aria-hidden="true">
              <circle cx="48" cy="48" r={r} className="fill-none stroke-muted" strokeWidth={9} />
              <circle
                cx="48"
                cy="48"
                r={r}
                className="fill-none stroke-primary transition-[stroke-dashoffset] duration-700 motion-reduce:transition-none"
                strokeWidth={9}
                strokeLinecap="round"
                strokeDasharray={circumference}
                strokeDashoffset={circumference * (1 - fraction)}
              />
            </svg>
            <span className="absolute inset-0 flex flex-col items-center justify-center">
              <span className="font-serif text-[26px] font-semibold leading-none tabular-nums">
                {done}/{due}
              </span>
              <span className="mt-0.5 text-[11px] text-muted-foreground">logged</span>
            </span>
          </div>
        )}
        <div className="min-w-0 flex-1">
          <p className="sr-only">{due > 0 ? `${done} of ${due} doses logged` : "Nothing due today"}</p>
          {due === 0 && (
            <p className="mb-1.5 text-[13px] font-semibold text-muted-foreground">Nothing due today</p>
          )}
          <ul className="flex flex-col gap-1.5">
            {listed.slice(0, MAX_LISTED).map(({ item, state }) => {
              const nextText = !failed ? regimenNextDueLabel(item, answeredToday(item), new Date()) : null;
              const dose = doseLabel(item.dose, item.dose_unit);
              return <li
                key={item.id}
                className={cn("flex items-center gap-2 text-[13.5px]", state === "off" && "text-muted-foreground")}
              >
                <span aria-hidden="true" className="flex size-4 shrink-0 items-center justify-center">
                  {state === "done" || state === "logged" ? (
                    <Check className="size-4 text-sage" strokeWidth={3} />
                  ) : state === "skipped" ? (
                    <Minus className="size-4 text-muted-foreground" strokeWidth={3} />
                  ) : state === "off" ? (
                    <span className="size-2.5 rounded-full border border-dashed border-muted-foreground" />
                  ) : (
                    <span
                      className={cn(
                        "size-2.5 rounded-full border-2 border-primary",
                        state === "partial" && "bg-primary",
                      )}
                    />
                  )}
                </span>
                <span className="min-w-0 [overflow-wrap:anywhere]">
                  {itemName(item, state === "due" || state === "partial", "font-semibold")}
                  {dose && <span> · {dose}</span>}
                  {item.exclude_from_processing && <Badge variant="outline">Kept private</Badge>}
                  <span className="text-muted-foreground">
                    {" · "}
                    <span>{state === "logged" ? `${item.doses_today} logged today` : todayStatus(item, day)}</span>
                    {nextText && <span className="block">{nextText}</span>}
                  </span>
                </span>
              </li>;
            })}
            {more.map(({ kind, n }) => (
              <li key={kind} className="text-[13.5px]">
                <Link
                  to={`/${kind === "medication" ? "medications" : "supplements"}/${encodeURIComponent(member.id)}`}
                  className="font-semibold text-primary hover:underline"
                >
                  {n} more {n === 1 ? kind : `${kind}s`}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </div>
      {low.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <h3 id="home-supply-low-h" className="text-[11.5px] font-bold uppercase tracking-[0.12em] text-muted-foreground">
            {SUPPLY_COPY.running_low_heading}
          </h3>
          <ul aria-labelledby="home-supply-low-h" className="flex flex-col gap-1 text-[13.5px]">
            {low.map(({ item, label }) => (
              <li key={item.id} className="[overflow-wrap:anywhere]">
                <Link to={regimenItemPath(item)} className={cn("font-medium hover:underline", supplyToneClass(item.supply!.status))}>
                  {label}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
      {canEdit && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-accent py-1.5 pl-3.5 pr-1.5">
            <span className="min-w-0 [overflow-wrap:anywhere] text-[13.5px] font-semibold">
              {next ? (
                <>
                  {itemName(next.item, true, "font-semibold")}
                  {nextDose && <span> · {nextDose}</span>}
                  {next.item.exclude_from_processing && <Badge variant="outline">Kept private</Badge>}
                  <span className="text-primary">
                    {" · "}
                    <span>{todayStatus(next.item, day)}</span>
                    {nextDueText && <span className="block">{nextDueText}</span>}
                  </span>
                </>
              ) : (
                <span className="text-muted-foreground">
                  {due > 0 ? "All logged for today" : "Taken one anyway?"}
                </span>
              )}
            </span>
            <button
              ref={launcher}
              type="button"
              onClick={() => setOpen(true)}
              className="min-h-[40px] shrink-0 rounded-[9px] bg-foreground px-3.5 text-[12.5px] font-bold text-background transition-colors hover:bg-foreground/90"
            >
              Log a dose
            </button>
          </div>
          <QuickDoseDialog
            familyId={familyId}
            members={members}
            defaultMemberId={member.id}
            open={open}
            onOpenChange={setOpen}
            onHandoff={handoff ? path => handoff(path, launcher) : undefined}
          />
          {dueItem && (
            <DueDoseDialog familyId={familyId} item={dueItem} onClose={() => setDueItem(null)} />
          )}
        </>
      )}
    </section>
  );
}

/** The due dose's dialog, answering the reminder that has gone out for it, if one has. */
function DueDoseDialog({ familyId, item, onClose }: { familyId: string; item: Supplement; onClose: () => void }) {
  // The bell's own query.
  const notes = useQuery({
    queryKey: ["notifications", familyId],
    queryFn: () => api.listNotifications(familyId),
  });
  const { snooze } = useNotificationActions(familyId);
  const note = openReminder(item, notes.data ?? [], new Date());
  return (
    <SupplementReminderDialog
      familyId={familyId}
      supplementId={item.id}
      memberId={item.member_id}
      canEdit
      notificationId={note?.id}
      dueOn={note?.due_on ?? undefined}
      reminderTime={note?.scheduled_time}
      onSnooze={note ? () => snooze.mutateAsync({ id: note.id, minutes: 60 }) : undefined}
      open
      onOpenChange={(o) => !o && onClose()}
    />
  );
}
