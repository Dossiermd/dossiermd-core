/**
 * What a section shows in place of its rows when it has none to show.
 *
 * "None in this archive" is a claim about the record, so it is only made once every dataset
 * behind the page has settled without a failure. A shard that is still loading, or that could
 * not be read, says so instead: a copy of record must never report missing data as absent data.
 */
import { EmptyState, LoadError } from "@/components/ui/feedback";
import type { ReactNode } from "react";
import type { DatasetStatus } from "~/data/store";

/** One status for a page built from several datasets: a failure wins, then a pending load. */
export function combinedStatus(...statuses: DatasetStatus[]): "error" | "loading" | "settled" {
  if (statuses.includes("error")) return "error";
  return statuses.some((s) => s === "idle" || s === "loading") ? "loading" : "settled";
}

export function SectionEmpty({
  status,
  icon,
  loading,
  title,
  description,
}: {
  /** Of every dataset the emptiness is judged from. */
  status: DatasetStatus | readonly DatasetStatus[];
  icon: ReactNode;
  loading: string;
  /** Shown only when the archive really holds none. */
  title: string;
  description?: string;
}) {
  const state = combinedStatus(...[status].flat());
  if (state === "error") {
    // No retry: the viewer is offline, and reading the same file again won't change it.
    return (
      <LoadError
        icon={icon}
        title="Couldn’t read part of this archive"
        description="Some of the files this page is built from couldn’t be opened, so it can’t be shown completely."
      />
    );
  }
  if (state === "loading") return <EmptyState icon={icon} title={loading} />;
  return <EmptyState icon={icon} title={title} description={description} />;
}
