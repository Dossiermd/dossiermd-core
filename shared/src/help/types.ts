import type { ComponentType } from "react";

/** A help-center category (top-level grouping in the sidebar). */
export interface HelpCategory {
  slug: string;
  title: string;
  /** One-line description shown on the landing page + category header. */
  description: string;
}

/**
 * A single help article. `Body` is a component so it can embed live, auth-aware
 * elements (deep links + one-click action buttons) via the helpers in
 * `help/components.tsx`. Search runs over title + summary + keywords + the article's
 * rendered text.
 */
export interface HelpArticle {
  slug: string; // unique; used in /help/:slug
  category: string; // category slug
  title: string;
  summary: string; // one line — shown on cards + used for search
  keywords?: string[]; // extra search terms beyond the visible text
  /** Primary in-app destination this article is about (deep link / action target). */
  appRoute?: string;
  related?: string[]; // related article slugs
  Body: ComponentType;
}
