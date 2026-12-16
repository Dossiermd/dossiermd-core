// TWIN: Android ui/OptionSearch.kt ↔ iOS UI/OptionSearch.swift — keep the rules identical.
export function foldForSearch(s: string): string {
  return s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase()
    .replace(/ς/g, "σ")
    .replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

export function buildSearchIndex<T extends { value: string; label: string }>(
  options: T[],
  keywords: Record<string, string[]>,
) {
  return options.map((option) => ({
    option,
    label: foldForSearch(option.label),
    aliases: (keywords[option.value] ?? []).map(foldForSearch),
    value: foldForSearch(option.value),
  }));
}

export function rankIndex<T extends { value: string; label: string }>(
  index: ReturnType<typeof buildSearchIndex<T>>,
  query: string,
): T[] {
  const q = foldForSearch(query);
  if (!q) return index.map((entry) => entry.option);
  const tiers: T[][] = [[], [], [], []];
  for (const { option, label, aliases, value } of index) {
    const tier = label === q || aliases.includes(q) || value === q
      ? 0
      : label.startsWith(q)
        ? 1
        : label.split(" ").some((word) => word.startsWith(q)) || aliases.some((alias) => alias.startsWith(q))
          ? 2
          : label.includes(q) || aliases.some((alias) => alias.includes(q))
            ? 3 : -1;
    if (tier >= 0) tiers[tier].push(option);
  }
  return tiers.flat();
}

export function rankOptions<T extends { value: string; label: string }>(
  options: T[],
  query: string,
  keywords: Record<string, string[]>,
): T[] {
  return rankIndex(buildSearchIndex(options, keywords), query);
}
