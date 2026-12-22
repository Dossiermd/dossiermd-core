/**
 * "Some of this page is missing": the counterpart of `SectionEmpty` for a page that still has
 * something to show. One failed part of a sharded dataset, or a failed secondary dataset (a
 * claim's documents, a regimen's doses), leaves a page that looks whole and isn't.
 *
 * Applied once, in `App.tsx`, around every section, from the datasets the registry says it
 * renders. The people are always included: without them nothing on any page can be attributed.
 */
import { LoadError } from "@/components/ui/feedback";
import type { DatasetKey } from "~/data/contract";
import { useAnyFailed } from "~/data/hooks";

export function IncompleteNotice({ datasets }: { datasets: readonly DatasetKey[] }) {
  // Both reads always run, so the hook order never changes.
  const people = useAnyFailed(["members"]);
  const own = useAnyFailed(datasets);
  if (!people && !own) return null;
  return (
    <LoadError
      variant="inline"
      className="mx-auto mb-4 max-w-4xl"
      title="This page may be incomplete."
      description={
        people
          ? "The list of people in this archive couldn’t be read, so entries may be shown without saying whose they are."
          : "Some of the files behind it couldn’t be read."
      }
    />
  );
}
