import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useQuery } from "@tanstack/react-query";
import { ChevronRight, HeartPulse, Share2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { FamilyHistoryCapture } from "@/components/FamilyHistoryCapture";
import { HereditaryConditions } from "@/components/HereditaryConditions";
import { PageHeader } from "@/components/PageHeader";
import { UnitSwitcher } from "@/components/UnitSwitcher";
import { Badge } from "@/components/ui/badge";
import { BlurredPreview, LoadError, PageSkeleton } from "@/components/ui/feedback";
import { Dot, SectionCard, type Tone } from "@/components/ui/section";
import { api, ApiError } from "@/lib/api";
import {
  mergeHereditaryExposures,
  sharedEntryDateLabel,
  sharedRelationLabel,
  sortSharedTimeline,
} from "@/lib/familyHistory";
import { familyHistoryPersonPath, rosterSelector } from "@/lib/familyHistoryNavigation";
import { onsetAgeLabel } from "@/lib/recordOnset";
import { recordDateGroup } from "@/lib/records";
import type { FamilyHistoryEntry } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useActiveMember } from "@/providers/ActiveMemberProvider";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

function patternLabel(p: string | null): string | null {
  if (!p) return null;
  return p
    .split("_")
    .map((w) => w[0].toUpperCase() + w.slice(1))
    .join(" ");
}

/** A shared-history entry as a timeline row (year gutter + rail dot + condition + provenance).
 *  Clicking through navigates to the relative's profile when they're identity-linked here.
 *  `subjectLabel` names a degree-0 entry: a condition shared about the subject themself. */
function EntryCard({ entry, subjectLabel, subjectId }: { entry: FamilyHistoryEntry; subjectLabel: string; subjectId: string }) {
  const pattern = patternLabel(entry.inheritance_pattern);
  const navigate = useNavigate();
  // The source person lives in a connected unit; only link through when they're
  // identity-linked to one of our own people (a profile we can actually open). The link keeps
  // whose history this is, so inspecting them never changes the subject.
  const href = entry.linked_member_id ? familyHistoryPersonPath(entry.linked_member_id, subjectId) : null;
  // The onset year — never the share date, which says nothing about when it began. A
  // year-precision entry shows its own year, never one taken from an invented day.
  const group = recordDateGroup(entry);
  const onsetYear = group.kind === "day" ? group.date.slice(0, 4) : group.kind === "year" ? String(group.year).padStart(4, "0") : null;
  const year = onsetYear ? `${entry.occurred_on_approximate ? "~" : ""}${onsetYear}` : null;
  const dotTone: Tone = entry.degree === 1 ? "clay" : entry.degree === 2 ? "plum" : "steel";
  const Tag = href ? "button" : "div";
  return (
    <Tag
      onClick={href ? () => navigate(href) : undefined}
      className={cn(
        "relative block w-full pb-4 text-left last:pb-0",
        href && "cursor-pointer transition-opacity hover:opacity-80",
      )}
    >
      <span className="absolute -left-[62px] top-0 w-11 text-right text-[10.5px] font-semibold text-ink-3">
        {year ?? (
          <span role="img" aria-label="Date unknown">
            —
          </span>
        )}
      </span>
      <Dot tone={dotTone} className="absolute -left-[15px] top-[5px] ring-[3px] ring-card" />
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 break-words">
          <p className="text-sm font-semibold">{entry.title}</p>
          <p className="mt-0.5 text-[11.5px] font-medium text-muted-foreground">
            {[
              entry.degree === 0 ? subjectLabel : (entry.source_member_name ?? "A relative"),
              entry.degree === 0 ? null : sharedRelationLabel(entry),
              `shared by ${entry.owner_family_name ?? "another unit"}`,
              sharedEntryDateLabel(entry),
              onsetAgeLabel(entry),
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
          {entry.body && <p className="mt-1.5 text-sm">{entry.body}</p>}
          <div className="mt-2 flex flex-wrap gap-1.5">
            <Badge variant="outline">Hereditary</Badge>
            {pattern && <Badge variant="outline">{pattern}</Badge>}
          </div>
        </div>
        {href && <ChevronRight className="size-4 shrink-0 text-muted-foreground" />}
      </div>
    </Tag>
  );
}

export function FamilyHistoryPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const { user } = useAuth();
  const { selfId, activeMemberId, adoptMember, setPageNavigator } = useActiveMember();
  const [search, setSearch] = useSearchParams();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });

  // The subject is pinned in `?member=` and validated against THIS family's roster before any
  // dependent read mounts. No selector → the header's person, else self, written back
  // once with replace. An explicit invalid one (another family's, deleted, malformed,
  // duplicated) is unavailable — never silently replaced by self — except while switching
  // family, when the old family's selector is replaced as part of that transition.
  const roster = members.data;
  const selector = useMemo(
    () => (roster ? rosterSelector(search, "member", roster.map((m) => m.id)) : null),
    [roster, search],
  );
  const fallback = roster?.some((m) => m.id === activeMemberId) ? activeMemberId : selfId;
  const subjectId = selector?.state === "valid" ? selector.id : "";
  // The family whose roster last resolved the selector — set once a roster has answered, so a
  // unit that loads late is not mistaken for a family switch.
  const resolvedFamily = useRef<string | undefined>(undefined);
  const familyChanged = resolvedFamily.current !== undefined && resolvedFamily.current !== familyId;
  useEffect(() => {
    if (!selector || !familyId) return;
    if (selector.state === "valid" || (selector.state === "invalid" && !familyChanged)) {
      resolvedFamily.current = familyId;
      return;
    }
    if (!fallback) return;
    resolvedFamily.current = familyId;
    const next = new URLSearchParams(search);
    next.delete("member");
    next.set("member", fallback);
    setSearch(next, { replace: true });
  }, [selector, familyChanged, fallback, familyId, search, setSearch]);
  // A valid subject is what the header shows on this page.
  useEffect(() => {
    if (subjectId && subjectId !== activeMemberId) adoptMember(subjectId);
    // Only when the pinned subject changes — not on every global-selection change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subjectId]);
  // The header switcher deliberately changes the subject: the pinned URL follows.
  const changeSubject = useCallback(
    (id: string) => {
      const next = new URLSearchParams(search);
      next.delete("member");
      next.set("member", id);
      setSearch(next, { replace: true });
    },
    [search, setSearch],
  );
  useEffect(() => {
    setPageNavigator(changeSubject);
    return () => setPageNavigator(null);
  }, [changeSubject, setPageNavigator]);
  const subjectUnavailable = selector?.state === "invalid" && !familyChanged;
  // Both reads are rooted at the subject on the server (which 404s a person from another
  // unit). The risk list is the uncapped, Tier-0-filtered aggregate the person page and the
  // report use. Refetched on every visit: kinship edits elsewhere don't invalidate them, and
  // there's no placeholder, so switching person never shows the previous person's rows.
  const hereditaryRisk = useFeatureQuery(["family_history"], {
    queryKey: ["hereditary-risk", familyId, subjectId],
    queryFn: ({ signal }) => api.hereditaryRisk(familyId!, subjectId, signal),
    enabled: !!familyId && !!subjectId,
    refetchOnMount: "always",
    staleTime: 0, // Readiness may resolve after mount; a visit still needs a fresh kinship walk.
  });
  const familyHistory = useFeatureQuery(["family_history"], {
    queryKey: ["family-history", familyId, subjectId],
    queryFn: ({ signal }) => api.familyHistory(familyId!, { root_member_id: subjectId }, signal),
    enabled: !!familyId && !!subjectId,
    refetchOnMount: "always",
    staleTime: 0, // Readiness may resolve after mount; a visit still needs a fresh kinship walk.
  });

  const subject = members.data?.find((m) => m.id === subjectId);
  const isYou = !!subject && !!user && subject.user_id === user.id;
  const name = subject?.display_name;

  const sharedUnavailable = familyHistory.error instanceof ApiError && familyHistory.error.status === 404;
  const timeline = useMemo(
    () => sortSharedTimeline(sharedUnavailable ? [] : (familyHistory.data?.entries ?? [])),
    [familyHistory.data, sharedUnavailable],
  );
  // Section 2: everything the subject is exposed to — hereditary conditions in their blood
  // relatives, recorded here AND shared from connected families, one row per person + condition.
  const exposures = useMemo(
    () =>
      mergeHereditaryExposures(
        hereditaryRisk.data ?? [],
        sharedUnavailable ? [] : (familyHistory.data?.entries ?? []),
        subjectId,
      ),
    [hereditaryRisk.data, familyHistory.data, sharedUnavailable, subjectId],
  );

  const riskReads = [hereditaryRisk, familyHistory];
  const riskFailed = riskReads.filter((q) => q.isError);
  const retryRisk = () => riskFailed.forEach((q) => void q.refetch());
  const riskRetrying = riskFailed.some((q) => q.isFetching);

  let riskBody: ReactNode;
  if (riskReads.some((q) => q.isPending)) {
    riskBody = <PageSkeleton kind="list" rows={3} />;
  } else if (riskFailed.length > 0 && exposures.length === 0) {
    // Never "No hereditary conditions…" while a read failed — that would be a false all-clear.
    riskBody = (
      <LoadError
        title="Couldn’t load family history"
        description="We couldn’t fetch these hereditary conditions just now."
        onRetry={retryRisk}
        retrying={riskRetrying}
      />
    );
  } else {
    riskBody = (
      <>
        {riskFailed.length > 0 && (
          <LoadError
            variant="inline"
            className="mb-3"
            title="Some family history couldn’t be loaded"
            description="This list may be incomplete."
            onRetry={retryRisk}
            retrying={riskRetrying}
          />
        )}
        <HereditaryConditions
          items={exposures}
          emptyText={
            isYou
              ? "No hereditary conditions among your blood relatives yet. Flag a relative’s condition as hereditary when you record it, and it’ll appear here."
              : `No hereditary conditions among ${name ?? "this person"}’s blood relatives yet. Flag a relative’s condition as hereditary when you record it, and it’ll appear here.`
          }
        />
      </>
    );
  }

  let timelineBody: ReactNode;
  if (familyHistory.isPending) {
    timelineBody = <PageSkeleton kind="list" rows={4} />;
  } else if (familyHistory.isError && timeline.length === 0) {
    // Nothing (or nothing but an empty list) to fall back on: never "No shared family history
    // yet" next to a failed read.
    timelineBody = (
      <LoadError
        title="Couldn’t load shared family history"
        description={sharedUnavailable ? "This shared item is unavailable." : "Conditions shared by connected families are safe — we just couldn’t fetch them."}
        onRetry={() => void familyHistory.refetch()}
        retrying={familyHistory.isFetching}
      />
    );
  } else {
    timelineBody = (
      <>
        {/* A failed refresh keeps the rows that loaded earlier, and says so. */}
        {familyHistory.isError && (
          <LoadError
            variant="inline"
            className="mb-3"
            title="Couldn’t refresh shared family history"
            description="Showing what was loaded earlier."
            onRetry={() => void familyHistory.refetch()}
            retrying={familyHistory.isFetching}
          />
        )}
        {timeline.length > 0 ? (
          <div className="relative pl-[62px]">
            <span className="absolute left-[51px] top-1.5 bottom-1.5 w-0.5 bg-border" />
            {timeline.map((e) => (
              <EntryCard key={e.shared_id} entry={e} subjectId={subjectId} subjectLabel={isYou ? "You" : (name ?? "This person")} />
            ))}
          </div>
        ) : (
          <BlurredPreview
            icon={<HeartPulse />}
            title="No shared family history yet"
            description="When a connected relative logs a hereditary condition, it appears here automatically — with who it’s from and how closely you’re related."
            sample="list"
            action={
              <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <Share2 className="size-3.5" /> Connect with relatives to start receiving family
                history.
              </p>
            }
          />
        )}
      </>
    );
  }

  return (
    <div className="">
      <PageHeader
        title="Family history"
        description={
          isYou
            ? "Degrees are counted from you. Switch person in the header to see someone else’s."
            : name
              ? `Degrees are counted from ${name}. Switch person in the header to see someone else’s.`
              : undefined
        }
        actions={
          <>
            {familyId && subject && roster && (
              // Keyed by family: a relative saved in one family never carries into another's capture.
              <FamilyHistoryCapture key={familyId} familyId={familyId} subject={subject} members={roster} />
            )}
            <UnitSwitcher />
          </>
        }
      />

      {members.isError && !members.data ? (
        <LoadError
          title="Couldn’t load the people in this family"
          description="Their family history is safe — we just couldn’t fetch it."
          onRetry={() => void members.refetch()}
          retrying={members.isFetching}
        />
      ) : !members.data ? (
        <PageSkeleton kind="cards" rows={2} />
      ) : subjectUnavailable ? (
        <LoadError
          title="This family history isn’t available"
          description="The person may have been removed, or belong to another family. Choose someone in the header to see their family history."
        />
      ) : !subjectId ? (
        <PageSkeleton kind="cards" rows={2} />
      ) : (
        <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr))]">
          {/* The subject's aggregated risk — the actionable summary. */}
          <SectionCard
            label={
              isYou ? "Your hereditary risk" : name ? `${name}’s hereditary risk` : "Hereditary risk"
            }
          >
            <p className="mb-3 text-sm text-muted-foreground">
              {isYou
                ? "Every hereditary condition present in your blood relatives — shared from connected families and recorded here — so you and your clinician can see what you may be predisposed to."
                : `Every hereditary condition present in ${name ?? "this person"}’s blood relatives — shared from connected families and recorded here — so they and their clinician can see what they may be predisposed to.`}
            </p>
            {riskBody}
          </SectionCard>

          {/* The shared-history feed, as a dated timeline (newest onset first). */}
          <SectionCard label="Shared family history">{timelineBody}</SectionCard>
        </div>
      )}
    </div>
  );
}
