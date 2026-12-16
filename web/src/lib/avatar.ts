// Deterministic, reserved fallback avatar: the person's initials on a seeded,
// muted gradient. Shown until a real profile photo is uploaded.
//
// Seeded on the (normalised) display NAME — not an id — so the same person gets
// the SAME colours on every surface, including ones that only know the name (the
// top-right account menu, the admin users list), and so it matches across web and
// Android. The identical hash/palette is mirrored in Android `MemberAvatar.kt` —
// DO NOT change one without the other.

export interface GeneratedAvatar {
  from: string; // gradient start
  to: string; // gradient end
  fg: string; // readable foreground for the initials
}

// A small MUTED editorial palette (teal/sage/clay/ochre/plum/steel) — the reskin's
// accent hues at low saturation, rather than a full-wheel vivid hue. The name hash
// selects one entry, so avatars stay deterministic and on-brand. Keep this list and
// the formula byte-for-byte identical to Android `MemberAvatar.kt`.
const AVATAR_HUES = [174, 152, 16, 38, 288, 210]; // teal, sage, clay, ochre, plum, steel

/** Derive a muted gradient + readable text colour deterministically from a name. */
export function generatedAvatar(name: string): GeneratedAvatar {
  let h = 0;
  const seed = name.trim().toLowerCase();
  for (let i = 0; i < seed.length; i++) {
    h = (h * 31 + seed.charCodeAt(i)) & 0x7fffffff;
  }
  const hue = AVATAR_HUES[h % AVATAR_HUES.length];
  return {
    from: `hsl(${hue}, 48%, 64%)`,
    to: `hsl(${hue}, 46%, 49%)`,
    fg: `hsl(${hue}, 55%, 23%)`,
  };
}

// Leading title tokens a provider name may carry. Removed only from the INITIALS, never from
// the colour seed above (the full name keeps every existing hue).
// Twins: Android ui/MemberAvatar.kt PROVIDER_TITLES ↔ iOS UI/MemberAvatar.swift providerTitles.
const PROVIDER_TITLES = new Set(["dr", "dr.", "prof", "prof."]);

/**
 * Up to two initials for an avatar. The default branch is the generic person rule (first
 * letter of the first two words; "" for a blank name). `provider: true` first drops leading
 * whole "Dr"/"Dr."/"Prof"/"Prof." tokens (any case, repeated) and answers "?" when nothing is
 * left — "Dr Alice Brown" → "AB", never "DA"; "Drummer Alice" keeps "DA".
 * Twins: Android ui/MemberAvatar.kt `initials(name, provider)` ↔ iOS UI/MemberAvatar.swift
 * `initials(_:provider:)` (provider branch: first code point of each kept word, uppercased).
 */
export function initials(name: string, options?: { provider?: boolean }): string {
  if (!options?.provider) {
    return name
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map((p) => p[0]?.toUpperCase() ?? "")
      .join("");
  }
  const words = name.trim().split(/\s+/).filter(Boolean);
  let first = 0;
  while (first < words.length && PROVIDER_TITLES.has(words[first].toLowerCase())) first++;
  const letters = words
    .slice(first, first + 2)
    .map((word) => (Array.from(word)[0] ?? "").toUpperCase())
    .join("");
  return letters || "?";
}
