import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useRouteHeading } from "@/components/RouteFocus";
import { RegimenEventDisplayProvider, useLiveRegimenDisplay } from "@/components/RegimenEventDisplay";
import { aggregateRegimenVisible } from "@/lib/regimenDisplay";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, CalendarDays, FlaskConical, Inbox, Pill, TriangleAlert } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useLaunchGettingStarted, useOnboardingState } from "@/components/GettingStartedWizard";
import { ComingUpCard } from "@/components/home/ComingUpCard";
import { HomeCard } from "@/components/home/HomeCard";
import { MfaPromptCard } from "@/components/home/MfaPromptCard";
import { RecoveryPhrasePromptCard } from "@/components/home/RecoveryPhrasePromptCard";
import { GettingStartedPanel } from "@/components/home/GettingStartedPanel";
import { NowLine, type LaneStatus } from "@/components/home/NowLine";
import { TodayDoses } from "@/components/home/TodayDoses";
import { WhatChanged } from "@/components/home/WhatChanged";
import { MeasurementSparklines } from "@/components/MeasurementSparklines";
import { MemberAvatar } from "@/components/MemberAvatar";
import { AllClear, SignalList, SignalsUnavailable } from "@/components/SignalList";
import { LoadError, LoadingScreen, Spinner } from "@/components/ui/feedback";
import { IconTile, Segmented } from "@/components/ui/section";
import { api } from "@/lib/api";
import { ALLERGY_SEVERITY, allergySeverityRank } from "@/lib/allergies";
import { humanAuditAction } from "@/lib/auditLabels";
import { useFeatureFlags } from "@/lib/featureFlags";
import { homeInboxLine, inboxAttentionCount } from "@/lib/inbox";
import { comingUp, homeAnswer } from "@/lib/home";
import {
  autoLookback,
  buildTimeline,
  isFlag,
  LOOKBACKS,
  type LaneDomain,
  type Lookback,
  type TimelineLane,
} from "@/lib/homeTimeline";
import { useMarkOnboarding } from "@/lib/onboarding";
import { readState } from "@/lib/readState";
import { useUnitRole } from "@/lib/roles";
import { diffSignals, shiftDate, signalCoverage } from "@/lib/signals";
import { useSignalInput } from "@/lib/useSignals";
import { formatDate, formatDateTime, today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * Home — one screen where Me, What changed and the Dashboard used to be three.
 *
 * A dark band leads with the answer (one sentence from the signal sweep), today's doses, and the
 * timeline: every finding, overdue item, course and appointment on one date axis around Today.
 * Below it the same facts as lists, split into what's behind you (what needs you, what changed)
 * and what's now and ahead (coming up, your vitals). Nothing on this page is a new judgement —
 * it all comes from `lib/signals.ts`, so it can't disagree with itself.
 *
 * Degrades on purpose: a one-person record gets lanes by kind of record; too little to draw
 * becomes a sentence; a brand-new account gets the getting-started panel instead; a failed read
 * never lets any part of the page say "nothing needs you". Web-only by the user's decision.
 */

function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

const DOMAIN_ICON: Record<LaneDomain, ReactNode> = {
  readings: <Activity />,
  regimen: <Pill />,
  labs: <FlaskConical />,
  appointments: <CalendarDays />,
};

const LOOKBACK_OPTIONS = LOOKBACKS.map((d) => ({ value: String(d), label: `${d} days` }));

export function HomePage() {
  const { activeUnit } = useUnit();
  return <RegimenEventDisplayProvider familyId={activeUnit?.id ?? ""}><HomeContent /></RegimenEventDisplayProvider>;
}
function HomeContent() {
  const routeHeading = useRouteHeading();
  const privateDisplay = useLiveRegimenDisplay();
  useFormatPreferences();
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const { canEdit } = useUnitRole();
  const familyId = activeUnit?.id;
  // `settled`, not `isReady`, ends the "Checking…" states: a failed read never lands, so waiting
  // for every read would check forever. Every verdict below also needs `failed` empty.
  const { input: rawInput, settled: signalsSettled, members, failed, retry } = useSignalInput(familyId);
  const input = useMemo(() => rawInput ? { ...rawInput,
    supplements: rawInput.supplements?.filter(s => aggregateRegimenVisible(s, privateDisplay.selfId, privateDisplay.unlocked, false)),
  } : rawInput, [rawInput, privateDisplay.selfId, privateDisplay.unlocked]);
  const onboarding = useOnboardingState();
  const launch = useLaunchGettingStarted();
  const mark = useMarkOnboarding();

  const me =
    members.find((m) => m.user_id === user?.id) ?? members.find((m) => m.is_self) ?? members[0];
  const day = today();
  const [picked, setPicked] = useState<Lookback | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const auto = useMemo(() => (input ? autoLookback(input, day) : 7), [input, day]);
  const lookback = picked ?? auto;
  const diff = useMemo(
    () => (input ? diffSignals({ ...input, now: day }, lookback) : null),
    [input, day, lookback],
  );
  const timeline = useMemo(
    () =>
      input && diff
        ? buildTimeline(
            { ...input, now: day },
            { today: day, lookback, current: diff.current, resolved: diff.resolved, selfId: me?.id },
          )
        : null,
    [input, diff, day, lookback, me?.id],
  );
  const coverage = useMemo(() => (input ? signalCoverage(input, day) : null), [input, day]);

  const allergies = useFeatureQuery([], {
    queryKey: ["records", familyId, me?.id, "allergy"],
    queryFn: ({ signal }) => api.listRecords(familyId!, { member_id: me!.id }, signal),
    enabled: !!familyId && !!me,
  });
  const audit = useQuery({
    queryKey: ["audit", familyId, "recent_changes", 6],
    queryFn: async () => (await api.auditLog(familyId!, { view: "recent_changes" }, { limit: 6 })).items,
    enabled: !!familyId,
  });

  // Email in: unfiled forwarded emails join "Waiting on you". Same key as the nav badge + Inbox.
  const flag = useFeatureFlags();
  const inboxOn = !!familyId && canEdit && flag("email_in");
  const inboxCounts = useFeatureQuery(["email_in"], {
    queryKey: ["inbox", familyId, "counts"],
    queryFn: ({ signal }) => api.inboxCounts(familyId!, signal),
    enabled: inboxOn,
  });
  const inboxLine = homeInboxLine(inboxOn ? inboxAttentionCount(inboxCounts.data) : 0);
  const settled = signalsSettled && (!inboxOn || !inboxCounts.isPending);
  const failedReads = inboxOn && inboxCounts.isError ? [...failed, "Inbox"] : failed;
  const retryReads = () => {
    retry();
    if (inboxOn && inboxCounts.isError) void inboxCounts.refetch();
  };

  if (!activeUnit || !me) {
    // Queries do not retry, so a REJECTED roster is not loading: without this the page spun for
    // good over it. Only the people read can leave us without `me`.
    return failed.includes("people") ? (
      <LoadError
        title="Couldn't load your family."
        description="We couldn't load the people in this space just now."
        onRetry={retry}
      />
    ) : (
      <LoadingScreen />
    );
  }

  const firstName = (user?.display_name ?? me.display_name).split(" ")[0];
  const dayOne = onboarding.eligible && onboarding.allLoaded && !onboarding.hasRealActivity;
  const multiPerson = members.length > 1;
  const incomplete = failedReads.length > 0;

  // The lists speak to the reader: their own findings are "You" (as on the timeline), and the
  // window-over-window delta stays in What changed rather than crowding every row.
  const current = (diff?.current ?? []).map((s) => ({
    ...s,
    delta: undefined,
    memberName: s.memberId === me.id ? "You" : s.memberName,
  }));
  const flags = current.filter(isFlag);
  const needsList = flags.filter((s) => s.severity === "urgent" || s.severity === "attention");
  const watchList = flags.filter((s) => s.severity === "watch");
  const waiting = current.filter((s) => s.domain === "documents");
  const resolved = (diff?.resolved ?? []).map((s) =>
    s.memberId === me.id ? { ...s, memberName: "You" } : s,
  );
  const freshFlags = flags.filter((s) => s.change === "new").length;
  const answer = homeAnswer({
    needs: needsList.length,
    fresh: needsList.filter((s) => s.change === "new").length,
    urgent: needsList.filter((s) => s.severity === "urgent").length,
    failed: incomplete,
    sources: coverage?.sources ?? [],
    lookback,
  });

  // The chip is drawn only from a read that landed; a failed read is said in its place, since
  // "no chip" would otherwise read as "no severe allergy".
  const allergyRead = readState(allergies);
  const topAllergy = (allergies.data ?? [])
    .filter((r) => (r.record_type === "allergy" || r.record_type === "intolerance") && !r.ended_on)
    .sort((a, b) => allergySeverityRank(b) - allergySeverityRank(a))
    .find((r) => allergySeverityRank(r) >= 2);

  const nameOf = (id: string) =>
    id === me.id ? "You" : (members.find((m) => m.id === id)?.display_name ?? "Someone");

  const laneStatus = (lane: TimelineLane): LaneStatus | null => {
    if (lane.needs > 0)
      return {
        text: `${lane.needs} need${lane.needs === 1 ? "s" : ""} you`,
        tone: lane.worst === "urgent" ? "urgent" : "attention",
      };
    if (lane.watch > 0) return { text: `${lane.watch} to watch`, tone: "watch" };
    if (incomplete || !lane.memberId) return null;
    return (coverage?.byMember[lane.memberId]?.length ?? 0) > 0
      ? { text: "Nothing flagged", tone: "clear" }
      : null;
  };

  const laneAvatar = (lane: TimelineLane, size: number, decorative: boolean) => {
    const member = lane.memberId ? members.find((m) => m.id === lane.memberId) : undefined;
    if (member) {
      return (
        <MemberAvatar
          familyId={activeUnit.id}
          memberId={member.id}
          name={member.display_name}
          hasPhoto={member.has_photo}
          photoScanStatus={member.photo_scan_status}
          className="size-[30px] shrink-0 text-[11px]"
          decorative={decorative}
        />
      );
    }
    return (
      <span
        aria-hidden="true"
        className="flex shrink-0 items-center justify-center rounded-full bg-muted text-muted-foreground [&_svg]:size-4"
        style={{ width: size, height: size }}
      >
        {DOMAIN_ICON[lane.key as LaneDomain]}
      </span>
    );
  };

  const recent = audit.data ?? [];
  const visibleRegimens = (input?.supplements ?? []).filter(s => aggregateRegimenVisible(s, privateDisplay.selfId, privateDisplay.unlocked, false));
  const myDoses = visibleRegimens.filter(s => s.member_id === me.id);

  return (
    <div className="mx-auto flex max-w-[1180px] flex-col gap-6">
      <RecoveryPhrasePromptCard />
      <MfaPromptCard />
      {/* The dark band. `dark` scopes the app's own dark theme tokens to this subtree, so every
          colour inside is a real theme colour rather than a one-off. */}
      <section
        aria-label="Today"
        className="dark flex flex-col gap-3 rounded-[28px] border border-border bg-background p-2.5 text-foreground sm:p-3.5"
      >
        {dayOne ? (
          <GettingStartedPanel
            firstName={firstName}
            steps={onboarding.starterSteps}
            onStart={launch}
            onDismiss={() => void mark("welcome", "skipped")}
          />
        ) : (
          <>
            <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,340px)]">
              <div className="flex flex-col gap-4 p-3 sm:p-5">
                <div className="flex items-center gap-3">
                  <Link to={`/people/${me.id}`} aria-label="Your profile" className="rounded-full">
                    <MemberAvatar
                      familyId={activeUnit.id}
                      memberId={me.id}
                      name={me.display_name}
                      hasPhoto={me.has_photo}
                      photoScanStatus={me.photo_scan_status}
                      className="size-10 text-[13px] ring-2 ring-primary ring-offset-2 ring-offset-background"
                    />
                  </Link>
                  <span className="text-[11.5px] font-bold uppercase tracking-[0.14em] text-muted-foreground">
                    {formatDate(day, { weekday: "long", day: "numeric", month: "long" })}
                  </span>
                </div>
                <h1 ref={routeHeading} tabIndex={-1} className="font-serif text-[34px] font-semibold leading-[1.02] tracking-tight sm:text-[42px]">
                  {greeting()}, {firstName}.
                </h1>
                <p className="max-w-[640px] text-[16px] leading-relaxed text-foreground/85 sm:text-[17px]">
                  {settled ? answer : "Checking everything…"}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  {needsList.length + watchList.length > 0 && (
                    <a
                      href="#needs"
                      className="inline-flex min-h-[44px] items-center gap-2 rounded-xl bg-primary px-4 text-[14px] font-bold text-primary-foreground hover:bg-primary/90"
                    >
                      See what needs you
                      <ArrowRight className="size-4" aria-hidden="true" />
                    </a>
                  )}
                  {canEdit && (
                    <Link
                      to={`/measurements/${me.id}`}
                      className="inline-flex min-h-[44px] items-center rounded-xl border border-border px-4 text-[14px] font-semibold hover:bg-muted/50"
                    >
                      Log a reading
                    </Link>
                  )}
                  {topAllergy && (
                    <span className="inline-flex min-h-[44px] items-center gap-2 rounded-xl bg-muted px-3.5 text-[13px] font-semibold">
                      <TriangleAlert className="size-4 text-muted-foreground" aria-hidden="true" />
                      {topAllergy.title} allergy ·{" "}
                      {(ALLERGY_SEVERITY[String(topAllergy.details?.severity)]?.label ?? "Severe").toLowerCase()}
                    </span>
                  )}
                  {allergyRead.state === "unavailable" && (
                    <LoadError
                      variant="inline"
                      className="basis-full"
                      title="Couldn't load your allergies."
                      description="We couldn't check for a severe allergy just now."
                      onRetry={() => void allergies.refetch()}
                    />
                  )}
                </div>
              </div>
              <TodayDoses
                familyId={activeUnit.id}
                member={me}
                members={members}
                items={myDoses}
                canEdit={canEdit}
                failed={failed.includes("medications and supplements")}
                onRetry={retry}
              />
            </div>

            <div className="flex flex-col gap-3 rounded-[22px] bg-card p-4 sm:p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="font-serif text-[22px] font-semibold tracking-tight">
                  {timeline?.mode === "domains" ? "Your last few weeks" : "Everyone, over time"}
                </h2>
                <div className="flex items-center gap-3">
                  <span className="text-[12.5px] font-semibold text-muted-foreground">Look back</span>
                  <Segmented
                    size="sm"
                    label="Look back"
                    options={LOOKBACK_OPTIONS}
                    value={String(lookback)}
                    onChange={(v) => setPicked(Number(v) as Lookback)}
                  />
                </div>
              </div>
              {picked == null && auto > 7 && (
                <p className="text-[12.5px] text-muted-foreground">
                  Nothing new in the last 7 days, so this reaches back {auto}.
                </p>
              )}
              {timeline && settled ? (
                <NowLine
                  timeline={timeline}
                  selectedId={selectedId}
                  onSelect={(m) => setSelectedId(m?.id ?? null)}
                  laneStatus={laneStatus}
                  laneAvatar={laneAvatar}
                  incomplete={incomplete}
                />
              ) : (
                <p className="py-6 text-[14px] text-muted-foreground">Checking everything…</p>
              )}
            </div>
          </>
        )}
      </section>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_2px_minmax(0,1fr)] lg:gap-[22px]">
        <div className="flex min-w-0 flex-col gap-4">
          <div className="flex items-baseline justify-between gap-3 px-1">
            <h2 className="font-serif text-[28px] font-semibold tracking-tight">Behind you</h2>
            <span className="text-[12.5px] font-semibold text-muted-foreground">
              Last {lookback} days · {formatDate(shiftDate(day, -lookback), { day: "numeric", month: "short" })} –{" "}
              {formatDate(day, { day: "numeric", month: "short" })}
            </span>
          </div>

          <HomeCard
            id="needs"
            label="What needs you"
            title="What needs you"
            count={settled ? needsList.length : undefined}
            meta={needsList.length > 1 ? "Most pressing first" : undefined}
          >
            {!settled ? (
              <p className="py-2 text-[14px] text-muted-foreground">Checking everything…</p>
            ) : flags.length === 0 ? (
              incomplete ? (
                <SignalsUnavailable failed={failedReads} onRetry={retryReads} />
              ) : (
                <AllClear sources={coverage?.sources ?? []} />
              )
            ) : (
              <div className="flex flex-col">
                {needsList.length > 0 && (
                  <SignalList signals={needsList} showMember={multiPerson} selectedId={selectedId} />
                )}
                {watchList.length > 0 && (
                  <div className={needsList.length > 0 ? "mt-1.5 border-t border-border pt-3" : undefined}>
                    <p className="flex items-center gap-2 pb-1 text-[11px] font-bold uppercase tracking-[0.12em] text-steel">
                      Keep an eye on
                      <span className="rounded-full bg-muted px-2 py-px text-[11.5px] tracking-normal text-foreground/80">
                        {watchList.length}
                      </span>
                    </p>
                    <SignalList signals={watchList} showMember={multiPerson} selectedId={selectedId} />
                  </div>
                )}
                {incomplete && <SignalsUnavailable failed={failedReads} onRetry={retryReads} compact />}
              </div>
            )}
          </HomeCard>

          {settled && (
            <WhatChanged
              fresh={freshFlags}
              ongoing={flags.length - freshFlags}
              resolved={resolved}
              lookback={lookback}
              checked={(coverage?.sources.length ?? 0) > 0}
              incomplete={incomplete}
              showMember={multiPerson}
            />
          )}

          {(waiting.length > 0 || inboxLine ||
            (inboxOn && (inboxCounts.isPending || inboxCounts.isError))) && (
            <HomeCard title="Waiting on you">
              {inboxOn && inboxCounts.isPending ? (
                <Spinner className="size-4" />
              ) : inboxOn && inboxCounts.isError ? (
                <LoadError
                  variant="inline"
                  title="Couldn't load your Inbox."
                  onRetry={() => void inboxCounts.refetch()}
                  retrying={inboxCounts.isFetching}
                />
              ) : inboxLine && (
                <Link
                  to="/inbox"
                  className="flex items-center gap-3 rounded-2xl py-2 transition-colors hover:opacity-80"
                >
                  <IconTile tone="teal" size={42} className="rounded-[13px] [&_svg]:size-[19px]">
                    <Inbox aria-hidden="true" />
                  </IconTile>
                  <span className="min-w-0 flex-1 text-[15px] font-bold leading-snug text-foreground">
                    {inboxLine}
                  </span>
                </Link>
              )}
              {waiting.length > 0 && <SignalList signals={waiting} showMember={multiPerson} />}
            </HomeCard>
          )}
        </div>

        {/* The seam between what's behind and what's ahead — today, as on the timeline. */}
        <div aria-hidden="true" className="hidden flex-col items-center pt-3 lg:flex">
          <span className="size-3 shrink-0 rounded-full bg-primary" />
          <span className="w-0.5 flex-1 bg-primary/45" />
        </div>

        <div className="flex min-w-0 flex-col gap-4">
          <div className="flex items-baseline justify-between gap-3 px-1">
            <h2 className="font-serif text-[28px] font-semibold tracking-tight">Now &amp; ahead</h2>
            <Link to="/calendar" className="text-[13px] font-semibold text-primary hover:underline">
              Open calendar
            </Link>
          </div>
          {settled && (
            <ComingUpCard
              events={input?.events ?? []}
              groups={comingUp({ events: input?.events ?? [], supplements: visibleRegimens, today: day })}
              nameOf={nameOf}
              showMember={multiPerson}
              canEdit={canEdit}
              failed={failed.includes("appointments")}
            />
          )}
          <HomeCard
            title="Your vitals"
            meta={
              <Link to={`/measurements/${me.id}`} className="text-primary hover:underline">
                All measurements
              </Link>
            }
          >
            <MeasurementSparklines
              familyId={activeUnit.id}
              memberId={me.id}
              cols={2}
              variant="panel"
              className="mt-2"
            />
          </HomeCard>
        </div>
      </div>

      {recent.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1.5 rounded-[14px] border border-border px-4 py-3 text-[13px] text-foreground/80">
          <span className="text-[11px] font-bold uppercase tracking-[0.12em] text-muted-foreground">Latest</span>
          {recent.slice(0, 3).map((e, i) => (
            <span key={e.id ?? i} className="inline-flex items-center gap-3.5">
              {i > 0 && (
                <span aria-hidden="true" className="text-muted-foreground/60">
                  ·
                </span>
              )}
              <span>
                {humanAuditAction(e.action)}{" "}
                <span className="text-muted-foreground">
                  {e.actor_label} · {formatDateTime(e.created_at)}
                </span>
              </span>
            </span>
          ))}
          <Link to="/audit" className="ml-auto font-semibold text-primary hover:underline">
            Activity log
          </Link>
        </div>
      )}

      <p className="px-1 text-[12.5px] leading-relaxed text-muted-foreground">
        A summary of your own records, not medical advice. Values are compared against general
        reference ranges or ranges you’ve set — check anything concerning with your clinician.
      </p>
    </div>
  );
}
