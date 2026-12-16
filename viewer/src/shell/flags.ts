/**
 * What this archive's owner could see when they exported it.
 *
 * The archive carries a snapshot of the exporting user's feature toggles
 * (`ViewerContext`), and the viewer honours it so the offline copy looks like the app they
 * used — a person who hid "Menstrual cycle" doesn't want it back when they open their own
 * archive. Personal hiding composes with the saved display map:
 *
 *     no context  → everything is on (a CLI/operator export, or a legacy archive)
 *     otherwise   → (flags[key] ?? true) && !hidden_features.includes(key)
 *
 * This is historical display, never live authorization. Unlike web `operatorFlagValue`
 * and the Android/iOS repositories' live maps, legacy archives retain absent-means-on.
 * Native `legacyOfflineFeatureFlags` likewise preserves old history only when loading
 * a legacy vault; its Session.featureFlagsLive stays false.
 *
 * Data is never dropped on account of this — only rendering is. Hence `reveal`: the shell
 * offers "N sections hidden — show", which turns every key on without touching the archive,
 * so nothing an export contains is unreachable.
 */
import { NAV_GROUPS } from "@/lib/nav";
import type { ViewerContext } from "~/data/contract";
import { SECTIONS, type SectionDef } from "~/registry";

export interface ComposedFlags {
  flag: (key: string) => boolean;
  /** Keys the context hides (flag off, or hidden by the user), among the keys this build
   *  knows about. Independent of `reveal` — it answers "what is being held back?", which
   *  is what the reveal control counts. */
  hiddenKeys: string[];
}

/** Every feature key this build could be asked about: the registry's, plus the live app's
 *  nav (hub children included, since each child carries its own flag). */
export function flagKeys(sections: SectionDef[] = SECTIONS): string[] {
  const keys = new Set<string>();
  for (const section of sections) if (section.flag) keys.add(section.flag);
  for (const group of NAV_GROUPS) {
    for (const item of group.items) {
      if (item.flag) keys.add(item.flag);
      for (const child of item.hub ?? []) keys.add(child.flag);
    }
  }
  return [...keys];
}

export function composeFlags(
  ctx: ViewerContext | null,
  reveal: boolean,
  keys: string[] = flagKeys(),
): ComposedFlags {
  if (!ctx) return { flag: () => true, hiddenKeys: [] };
  const on = (key: string) => (ctx.flags[key] ?? true) && !ctx.hidden_features.includes(key);
  return {
    flag: (key) => reveal || on(key),
    hiddenKeys: keys.filter((key) => !on(key)),
  };
}
