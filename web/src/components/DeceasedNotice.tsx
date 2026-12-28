import type { ReactNode } from "react";
import type { Member } from "@/lib/types";

/** Under a person picker or a dialog's heading: the entry is for someone marked deceased. Renders
 *  nothing for anyone else. `children` replaces the advice after "… is marked deceased". */
export function DeceasedNotice({ person, children = ". Only continue if you are recording past history." }: {
  person: Pick<Member, "display_name" | "is_deceased"> | undefined;
  children?: ReactNode;
}) {
  if (!person?.is_deceased) return null;
  return (
    <p role="status" className="rounded-md border border-ochre/40 bg-ochre-tint px-3 py-2 text-xs text-foreground">
      {person.display_name} is marked deceased{children}
    </p>
  );
}

/** For anything that would remind: the server never reminds about a deceased person. */
export const DECEASED_NO_REMINDERS = ", so no reminders will be sent.";
