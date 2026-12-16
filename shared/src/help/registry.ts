import { ARTICLES, CATEGORIES } from "./content";
import type { HelpArticle, HelpCategory } from "./types";

export { ARTICLES, CATEGORIES };

const BY_SLUG = new Map(ARTICLES.map((a) => [a.slug, a]));
const CAT_BY_SLUG = new Map(CATEGORIES.map((c) => [c.slug, c]));

export function getArticle(slug: string | undefined): HelpArticle | undefined {
  return slug ? BY_SLUG.get(slug) : undefined;
}

export function getCategory(slug: string): HelpCategory | undefined {
  return CAT_BY_SLUG.get(slug);
}

export function articlesInCategory(catSlug: string): HelpArticle[] {
  return ARTICLES.filter((a) => a.category === catSlug);
}

export interface SearchHit {
  article: HelpArticle;
  score: number;
}

// Twins: Android ui/help/HelpContent.kt and iOS Help/HelpContentB.swift.
export const HELP_NO_MATCHES = "No articles match all those words. Try fewer words or browse a topic.";
export const HELP_NOT_FOUND = "Article not found";
export const HELP_UNAVAILABLE = "This help article is unavailable.";
export const HELP_SEARCH = "Search help";
export const HELP_BROWSE = "Browse help";

const fold = (text: string) => text.toLowerCase().replace(/\s+/g, " ").trim();
const ordinal = (a: string, b: string) => a < b ? -1 : a > b ? 1 : 0;

/** AND eligibility, then title phrase, exact multiword alias, weights, title and slug.
 * Twins: Android ui/help/HelpContent.kt, iOS Help/HelpContentB.swift (UTF-16 order). */
export function rankHelpArticles(
  query: string, articles: HelpArticle[], categories: HelpCategory[], limit = 20,
): SearchHit[] {
  const terms = [...new Set(fold(query).split(" ").filter(Boolean))];
  if (!terms.length || limit <= 0) return [];
  const phrase = terms.join(" ");
  const hits = articles.flatMap((article) => {
    const title = fold(article.title);
    const summary = fold(article.summary);
    const aliases = (article.keywords ?? []).map(fold);
    const keywords = aliases.join(" ");
    const category = fold(categories.find((c) => c.slug === article.category)?.title ?? "");
    if (!terms.every((term) => [title, summary, keywords, category].some((field) => field.includes(term)))) return [];
    let score = 0;
    for (const term of terms) {
      if (title.includes(term)) score += title.startsWith(term) ? 12 : 8;
      if (summary.includes(term)) score += 4;
      if (keywords.includes(term)) score += 3;
      if (category.includes(term)) score += 1;
    }
    return [{ article, score, title, titlePhrase: title.includes(phrase), alias: terms.length > 1 && aliases.includes(phrase) }];
  });
  return hits.sort((a, b) => Number(b.titlePhrase) - Number(a.titlePhrase)
    || Number(b.alias) - Number(a.alias) || b.score - a.score
    || ordinal(a.title, b.title) || ordinal(a.article.slug, b.article.slug))
    .slice(0, limit).map(({ article, score }) => ({ article, score }));
}

export function searchArticles(query: string, limit = 20): SearchHit[] {
  return rankHelpArticles(query, ARTICLES, CATEGORIES, limit);
}
