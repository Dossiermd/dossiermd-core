import type { UseQueryResult } from "@tanstack/react-query";
import { readFailed } from "@/components/ConnectionLinks";
import { LoadError } from "@/components/ui/feedback";
import type { Member } from "@/lib/types";

/** The notice above connection controls that pick one of your people: without the list they are
 *  not offered, and an empty picker would say you have nobody. Nothing while the read is fine. */
export function PeopleLoadError({ members, className }: { members: UseQueryResult<Member[]>; className?: string }) {
  if (!readFailed(members)) return null;
  return (
    <LoadError
      variant="inline"
      className={className}
      title="Couldn't load your people"
      description={members.data ? "The lists of people below may be out of date." : "You can choose who to link or share once they load."}
      onRetry={() => void members.refetch()}
      retrying={members.isFetching}
    />
  );
}
