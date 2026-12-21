import { outcomeUnknown } from "./writeOutcome";

/** DossierMD itself says the record is not there, so there is nothing left to delete. */
export function alreadyDeleted(error: unknown): boolean {
  const { status, isApiResponse } = (error ?? {}) as { status?: unknown; isApiResponse?: unknown };
  return status === 404 && isApiResponse === true;
}

/**
 * What a delete that did not succeed says, inside the confirmation that sent it. Null when there
 * is no failure. A lost answer may have deleted the record anyway, and trying again is safe. A 404
 * from DossierMD means there is nothing left to delete: say so, and never report a success that the
 * server did not confirm. Hosts refresh their list on failure too, so it shows what is stored.
 */
export function deleteFailure(error: unknown, message: string): string | null {
  if (!error) return null;
  if (outcomeUnknown(error))
    return "DossierMD didn't answer, so we can't tell whether this was deleted. You can safely try again.";
  if (alreadyDeleted(error))
    return "This is no longer here. It may already have been deleted.";
  return message;
}
