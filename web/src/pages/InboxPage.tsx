import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useFormatPreferences } from "@/lib/formatPreferences";
import { Inbox as InboxIcon } from "lucide-react";
import { useNavigate, useParams } from "react-router-dom";
import { InboxItemView } from "@/components/inbox/InboxItemView";
import { EmailInCard } from "@/components/settings/EmailInCard";
import { PageHeader } from "@/components/PageHeader";
import { EmptyState, LoadError, PageSkeleton } from "@/components/ui/feedback";
import { DividedList, SectionCard, StatusPill } from "@/components/ui/section";
import { api } from "@/lib/api";
import {
  deletesInDays,
  deletesInLabel,
  groupBySection,
  inboxItemTitle,
  labHintLabel,
  sectionLabel,
  type InboxItem,
} from "@/lib/inbox";
import { useUnitRole } from "@/lib/roles";
import { cn, formatDateTime } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const EMPTY_BODY =
  "Forward results, letters or appointment emails to your DossierMD address and they'll appear here.";

function InboxRow({
  item,
  selected,
  now,
  onSelect,
}: {
  item: InboxItem;
  selected: boolean;
  now: number;
  onSelect: () => void;
}) {
  useFormatPreferences();
  const hint = labHintLabel(item.lab_hint_count);
  const meta = [
    item.subject ? item.from_address : null,
    formatDateTime(item.received_at),
    deletesInLabel(deletesInDays(Date.parse(item.expires_at), now)),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-current={selected || undefined}
      className={cn(
        "flex w-full items-start gap-3 py-2.5 text-left transition-colors",
        selected ? "text-primary" : "hover:opacity-80",
      )}
    >
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium">{inboxItemTitle(item.subject, item.from_address)}</p>
        <p className="mt-0.5 truncate text-[12px] font-medium text-muted-foreground">{meta}</p>
      </div>
      {hint && <StatusPill className="shrink-0 bg-accent text-primary">{hint}</StatusPill>}
    </button>
  );
}

/**
 * Email in — forwarded emails waiting to be filed. List + item on wide screens; they
 * swap on small ones (like Support). The server returns only the signed-in login's own items.
 */
export function InboxPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id;
  const { canEdit } = useUnitRole();
  // The read-only demo visitor is a viewer who still owns the seeded demo Inbox (read only).
  const { user } = useAuth();
  const canRead = canEdit || !!user?.is_demo;
  const { itemId } = useParams<{ itemId?: string }>();
  const navigate = useNavigate();
  const items = useFeatureQuery([], {
    queryKey: ["inbox", familyId],
    queryFn: ({ signal }) => api.listInbox(familyId!, signal),
    enabled: !!familyId && canRead,
    // The demo Inbox is fixed: polling would only cost the shared demo a cipher open per tick.
    refetchInterval: (q) =>
      !user?.is_demo &&
      (q.state.data ?? []).some((i) => i.status === "received" || i.status === "processing")
        ? 5000
        : false,
  });
  const now = Date.now();
  const rows = items.data ?? [];

  let body;
  if (!canRead) {
    body = (
      <EmptyState
        icon={<InboxIcon />}
        title="View-only access"
        description="Filing forwarded emails requires Can edit access. Ask a family owner or admin if you need to file records."
      />
    );
  } else if (items.isPending) {
    body = <PageSkeleton kind="list" rows={4} />;
  } else if (items.isError && !items.data) {
    body = (
      <LoadError
        title="Couldn't load your Inbox."
        onRetry={() => void items.refetch()}
        retrying={items.isFetching}
      />
    );
  } else if (rows.length === 0 && !itemId) {
    // Turn email in on (or read the address to forward to) right here, not via Settings.
    body = (
      <div className="space-y-4">
        <EmptyState icon={<InboxIcon />} title="Nothing to file" description={EMPTY_BODY} />
        <EmailInCard showInboxLink={false} />
      </div>
    );
  } else {
    body = (
      <div
        className={cn(
          "grid items-start gap-4",
          itemId && "lg:grid-cols-[minmax(260px,340px)_1fr]",
        )}
      >
        <div className={cn("space-y-4", itemId && "hidden lg:block")}>
          {groupBySection(rows).map((group) => (
            <SectionCard key={group.section}>
              <h2 className="mb-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-3">
                {sectionLabel(group.section)}
              </h2>
              <DividedList>
                {group.items.map((item) => (
                  <InboxRow
                    key={item.id}
                    item={item}
                    now={now}
                    selected={item.id === itemId}
                    onSelect={() => navigate(`/inbox/${item.id}`)}
                  />
                ))}
              </DividedList>
            </SectionCard>
          ))}
        </div>
        {itemId && familyId && (
          <InboxItemView
            key={itemId}
            familyId={familyId}
            itemId={itemId}
            onClose={() => navigate("/inbox")}
          />
        )}
      </div>
    );
  }

  return (
    <div>
      <PageHeader title="Inbox" />
      {body}
    </div>
  );
}
