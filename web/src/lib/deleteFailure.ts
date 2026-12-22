import { outcomeUnknown } from "./writeOutcome";

/** DossierMD itself says the record is not there, so there is nothing left to delete. */
export function alreadyDeleted(error: unknown): boolean {
  const { status, isApiResponse } = (error ?? {}) as { status?: unknown; isApiResponse?: unknown };
  return status === 404 && isApiResponse === true;
}

/**
 * Whether the record is gone, so the host's list needs a refresh. Not after any other failure: with
 * the connection down that read fails too, and a page that then shows its error state would take
 * the open confirmation, or an unsaved draft beside it, off the screen.
 */
export function deleteLanded(error: unknown): boolean {
  return !error || alreadyDeleted(error);
}

/**
 * What a delete that did not succeed says, inside the confirmation that sent it. Null when there
 * is no failure. A lost answer may have deleted the record anyway, and trying again is safe. A 404
 * from DossierMD means there is nothing left to delete: say so, and never report a success that the
 * server did not confirm. Any other refusal is DossierMD's own sentence (locked keys, view-only
 * access), because trying again alone would not help.
 */
export function deleteFailure(error: unknown, message: string): string | null {
  if (!error) return null;
  if (outcomeUnknown(error))
    return "DossierMD didn't answer, so we can't tell whether this was deleted. You can safely try again.";
  if (alreadyDeleted(error))
    return "This is no longer here. It may already have been deleted.";
  const { message: reason, status, isApiResponse } = error as { message?: string; status?: unknown; isApiResponse?: unknown };
  return isApiResponse === true && typeof status === "number" && reason ? reason : message;
}
