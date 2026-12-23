/** What keeping a disconnected family's people could not keep.
 *  TWIN: Android ui/ConnectionsScreen.kt ↔ iOS Screens/ConnectionsScreen.swift. Change together. */

/** The names of a family that only its own devices can read are not copied; the server
 *  (`_preserve_other_unit_members`) stores this stand-in instead. */
export const keptNamesNote = (family: string) =>
  `A name we can't read becomes "Relative from ${family}" until you change it.`;

/** Null when every family link came along. */
export const linksNotKeptMessage = (count: number): string | null =>
  count > 0
    ? `${count} family ${count === 1 ? "link" : "links"} couldn't be kept. Check how the people in your tree are related.`
    : null;
