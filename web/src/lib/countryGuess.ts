/**
 * A best-effort guess at the signing-up user's country, used ONLY to pre-select the
 * country picker — visible, editable, and never submitted without them seeing it.
 *
 * Everything here comes from data the browser already holds about ITSELF: the device
 * timezone and the language setting. **Nothing is derived from the IP address.** That is
 * a product ruling, not an implementation detail — SECURITY.md states geo targeting "uses
 * the user's self-declared `User.country`, not IP inspection". Pre-filling from the device keeps the field self-declared: the user sees
 * the guess and confirms or changes it. The nearest precedent is that same sign-in page,
 * which hints a data region from the device timezone.
 *
 * Timezone beats language deliberately: an American in Berlin reads `en-US` but LIVES in
 * Germany, and the question is where they are.
 */
import { COUNTRIES, isCountryCode } from "./countries";
import { deviceTimeZone } from "./utils";

type TimeZonesFor = (region: string) => string[] | undefined;

/** The browser's own region→timezone table, if this engine exposes it (Intl Locale Info). */
function nativeTimeZonesFor(): TimeZonesFor | undefined {
  const Locale = (Intl as { Locale?: unknown }).Locale as
    | (new (tag: string) => { getTimeZones?: () => string[]; timeZones?: string[] })
    | undefined;
  if (!Locale) return undefined;
  return (region: string) => {
    try {
      const loc = new Locale(`und-${region}`);
      // The proposal shipped as a `timeZones` getter first and a `getTimeZones()` method
      // later; engines in the wild have one or the other.
      return typeof loc.getTimeZones === "function" ? loc.getTimeZones() : loc.timeZones;
    } catch {
      return undefined;
    }
  };
}

/** timezone (lower-cased) → ISO country code, over the codes the picker can offer. */
function buildIndex(timeZonesFor: TimeZonesFor): Map<string, string> {
  const map = new Map<string, string>();
  for (const { code } of COUNTRIES) {
    for (const zone of timeZonesFor(code) ?? []) {
      // First writer wins: a zone belongs to one country, and iterating our own ISO list
      // keeps the result inside the set the picker can actually offer.
      if (!map.has(zone.toLowerCase())) map.set(zone.toLowerCase(), code);
    }
  }
  return map;
}

let nativeIndex: Map<string, string> | undefined;

export function guessCountryCode(
  opts: { timeZone?: string; language?: string; timeZonesFor?: TimeZonesFor } = {},
): string | undefined {
  const lookup = "timeZonesFor" in opts ? opts.timeZonesFor : nativeTimeZonesFor();

  // 1. Where the device thinks it is.
  const zone = opts.timeZone ?? deviceTimeZone();
  if (zone && lookup) {
    // A caller-supplied table (tests) is never memoised into the native one.
    const index = opts.timeZonesFor
      ? buildIndex(opts.timeZonesFor)
      : (nativeIndex ??= buildIndex(lookup));
    const hit = index.get(zone.toLowerCase());
    if (hit) return hit;
  }

  // 2. What language the device is set to — weaker, but it is something.
  const region = regionOf(opts.language ?? navigatorLanguage());
  if (region && isCountryCode(region)) return region;

  // 3. Say nothing rather than guess. The field is required, so the user will pick.
  return undefined;
}

function navigatorLanguage(): string {
  try {
    return typeof navigator === "undefined" ? "" : (navigator.language ?? "");
  } catch {
    return "";
  }
}

function regionOf(language: string): string | undefined {
  if (!language) return undefined;
  try {
    const Locale = (Intl as { Locale?: unknown }).Locale as
      | (new (tag: string) => { region?: string })
      | undefined;
    if (Locale) {
      // The EXPLICIT region only — never `maximize()`. ICU maximises a bare or
      // unknown-region tag by adding the most likely one, so "en" AND "en-ZZ" both come
      // back as "US". That would silently pre-fill the United States for anyone whose
      // browser reports no usable region, which is precisely the wrong guess to make
      // quietly on a field that decides whether we serve them.
      const region = new Locale(language).region;
      if (region) return region.toUpperCase();
      return undefined;
    }
  } catch {
    // An unparseable tag (e.g. the underscore form "en_US") falls through to the split.
  }
  // "en-GB" → "GB". A bare "en" has no region, and we leave it that way.
  const parts = language.split(/[-_]/);
  const tail = parts.length > 1 ? parts[parts.length - 1] : "";
  return /^[A-Za-z]{2}$/.test(tail) ? tail.toUpperCase() : undefined;
}
