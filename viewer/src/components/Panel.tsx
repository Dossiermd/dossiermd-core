/**
 * A titled block of a page, with the answer for when it has nothing in it.
 *
 * The person page and the condition hubs both grew their own copy of this — one concept, two
 * components, which is exactly the drift the canonical-components rule exists to stop. This is
 * the one of them.
 *
 * The heading is what names the section for a screen reader (`aria-labelledby`), so the id is
 * derived from the title and the title is never optional. Pass `children` only when there is
 * something to show — a nullish or `false` body renders `empty` instead, which is what lets a
 * caller write `{rows.length > 0 && <Table/>}` and get the right thing either way.
 */
import { LoadError } from "@/components/ui/feedback";
import type { ReactNode } from "react";
import { combinedStatus } from "~/components/SectionEmpty";
import type { DatasetStatus } from "~/data/store";

export function Panel({
  title,
  status = "ready",
  empty,
  children,
}: {
  title: string;
  /** Of the dataset the body comes from: `empty` is only said once it has been read. */
  status?: DatasetStatus;
  /** Shown when there is no body. Omit it to render nothing at all. */
  empty?: ReactNode;
  children?: ReactNode;
}) {
  const id = `panel-${title.toLowerCase().replace(/\W+/g, "-")}`;
  const state = combinedStatus(status);
  const hasBody = children != null && children !== false;
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="text-sm font-semibold uppercase tracking-[0.14em] text-ink-3">
        {title}
      </h2>
      {hasBody ? (
        <div className="mt-3">{children}</div>
      ) : state === "error" ? (
        <LoadError
          variant="inline"
          className="mt-3"
          title="Couldn’t read this part of the archive."
        />
      ) : state === "loading" ? (
        <p className="mt-2 text-sm text-muted-foreground">Loading…</p>
      ) : empty != null ? (
        <p className="mt-2 text-sm text-muted-foreground">{empty}</p>
      ) : null}
    </section>
  );
}
