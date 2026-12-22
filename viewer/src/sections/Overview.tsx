import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * The archive's front page: who is in it, what it holds, and where it came from.
 *
 * This is the first thing a reader sees — possibly years after the export, possibly not the
 * person who made it — so it answers the three questions in that order and links into every
 * section this build actually has. A count whose page isn't in this build still shows: the
 * number is the honest inventory of the archive, not of the viewer, and `data/` holds the
 * rows either way.
 */
import { MemberAvatar } from "@/components/MemberAvatar";
import { formatDate, titleCase } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Users } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import { SectionEmpty } from "~/components/SectionEmpty";
import { useBoot, useDataset } from "~/data/hooks";
import type { MemberRow } from "~/data/datasets";
import { sectionForRoute, tileFor, type SectionDef } from "~/registry";
import { useRouteHeading } from "~/shell/RouteFocus";
import { memberSummary } from "./People";

export function Overview({ sections }: { sections: SectionDef[] }) {
  useFormatPreferences();
  const boot = useBoot();
  const { rows: members, status } = useDataset("members");
  const { pathname } = useLocation();
  // The family-name h1 is this route's heading: Back to the overview, and a dialog
  // whose launcher is gone, land on it.
  const headingRef = useRouteHeading();
  if (!boot) return null;
  const { manifest, viewer_context: ctx } = boot;
  const counts = Object.entries(manifest.counts ?? {}).filter(([, n]) => n > 0);
  // Where a tile may point: any section with a fixed address other than this page's (a tile
  // linking back to the page you're reading is a dead end dressed as a link).
  const targets = sections.filter((s) => s.path !== pathname && !s.path.includes(":"));

  return (
    <div className="mx-auto max-w-5xl space-y-8">
      <header>
        <h1 ref={headingRef} tabIndex={-1} className="font-serif text-3xl font-semibold tracking-tight">{manifest.family.name}</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          A complete, read-only copy exported on {formatDate(manifest.created_at)}
          {ctx ? ` by ${ctx.user.display_name}` : ""}.
        </p>
        {!ctx && (
          <p className="mt-1 text-sm text-muted-foreground">
            This archive was exported without a signed-in user, so every section is shown —
            nothing is filtered to one person&rsquo;s settings.
          </p>
        )}
      </header>

      <section aria-labelledby="overview-people">
        <h2 id="overview-people" className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
          People
        </h2>
        <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {members.map((member) => (
            <PersonCard key={member.id} member={member} sections={sections} />
          ))}
        </div>
        {members.length === 0 && (
          <SectionEmpty
            status={status}
            icon={<Users />}
            loading="Loading people…"
            title="This archive lists no people"
          />
        )}
      </section>

      <section aria-labelledby="overview-contents">
        <h2
          id="overview-contents"
          className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3"
        >
          What&rsquo;s in it
        </h2>
        <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {counts.map(([key, n]) => (
            <CountTile key={key} dataset={key} count={n} targets={targets} />
          ))}
        </div>
        <p className="mt-3 text-xs text-ink-3">
          Everything counted here is in the archive&rsquo;s{" "}
          <code className="rounded bg-muted px-1 py-0.5 text-foreground">data/</code> folder,
          whether or not this viewer has a page for it.{" "}
          {/* The About page is not a nav item (the app has no such page), so this is how a
              reader reaches the archive's own provenance + coverage report. */}
          <Link to="/about" className="font-semibold text-primary hover:underline">
            About this archive
          </Link>
          .
        </p>
      </section>
    </div>
  );
}

function PersonCard({ member, sections }: { member: MemberRow; sections: SectionDef[] }) {
  const detail = memberSummary(member);
  const body = (
    <>
      <MemberAvatar memberId={member.id} name={member.display_name} className="size-11" decorative />
      <span className="min-w-0">
        <span className="block truncate font-semibold">{member.display_name}</span>
        {detail && <span className="block truncate text-xs text-muted-foreground">{detail}</span>}
      </span>
    </>
  );
  // The person page arrives with a later section; until then the card is just a card.
  const person = sectionForRoute("/person/:id", sections);
  return (
    <Card className="p-4">
      {person ? (
        <Link
          to={`/person/${member.id}`}
          className="flex items-center gap-3 rounded-lg transition-colors hover:text-primary"
        >
          {body}
        </Link>
      ) : (
        <span className="flex items-center gap-3">{body}</span>
      )}
    </Card>
  );
}

function CountTile({
  dataset,
  count,
  targets,
}: {
  dataset: string;
  count: number;
  targets: SectionDef[];
}) {
  // The curated label + home (`registry.DATASET_TILES`) rather than a title-cased key: the
  // reader should see "Medications & supplements" and land on the regimen, not "Supplements"
  // pointing at whichever page happens to list the rows first.
  const { label, section } = tileFor(dataset, targets);
  const inner = (
    <>
      <span className="block font-serif text-2xl font-semibold tabular-nums">{count}</span>
      <span className="block text-xs text-muted-foreground">{label || titleCase(dataset)}</span>
    </>
  );
  if (!section) {
    return <Card className="p-4">{inner}</Card>;
  }
  return (
    <Card className="p-4 transition-colors hover:border-primary/40">
      <Link to={section.path} className="block hover:text-primary">
        {inner}
      </Link>
    </Card>
  );
}
