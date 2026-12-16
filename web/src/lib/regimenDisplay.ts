import type { CalendarEvent, Supplement } from "./types";
import { regimenVocabulary } from "./supplements";
export { REGIMEN_PRIVACY_COPY } from "@dossiermd/shared/regimenPrivacy";

// TWIN: Android ui/RegimenDisplay.kt / iOS UI/RegimenDisplay.swift.
// View values only: stored events and outward notifications must remain neutral.
export function aggregateRegimenVisible(item: Supplement, selfMemberId: string | null | undefined,
  unlocked: boolean, countsOnly: boolean): boolean {
  return !item.exclude_from_processing ||
    (unlocked && !countsOnly && selfMemberId != null && item.member_id === selfMemberId);
}

export function regimenEventDisplay(event: CalendarEvent, item: Supplement | null | undefined,
  selfMemberId: string | null | undefined, unlocked: boolean, countsOnly: boolean)
  : { title: string; keptPrivate: boolean } {
  if (!event.supplement_id || !item || event.supplement_id !== item.id || event.member_id !== item.member_id)
    return { title: event.title, keptPrivate: false };
  const neutral = regimenVocabulary(item.kind).reminder;
  if (!unlocked || countsOnly) return { title: neutral, keptPrivate: false };
  if (!item.exclude_from_processing) return { title: event.title, keptPrivate: false };
  if (!aggregateRegimenVisible(item, selfMemberId, unlocked, countsOnly))
    return { title: neutral, keptPrivate: false };
  return { title: `Take ${item.name}`, keptPrivate: true };
}
