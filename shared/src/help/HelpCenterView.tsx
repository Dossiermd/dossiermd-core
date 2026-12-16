import {
  Archive,
  ArrowLeft,
  ArrowRight,
  Activity,
  BookOpen,
  CalendarDays,
  ChevronRight,
  Dumbbell,
  FileText,
  Pill,
  Plug,
  Rocket,
  Search,
  Settings,
  Share2,
  Shield,
  ThumbsDown,
  ThumbsUp,
  UtensilsCrossed,
  Users,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { Card } from "../ui/card";
import { Input } from "../ui/input";
import { DividedList, IconTile, SectionLabel, type Tone } from "../ui/section";
import { cn } from "../lib/cn";
import { useArticleVisible, useHelpChrome } from "./context";
import {
  ARTICLES,
  CATEGORIES,
  articlesInCategory,
  getArticle,
  getCategory,
  HELP_BROWSE,
  HELP_NOT_FOUND,
  HELP_NO_MATCHES,
  HELP_SEARCH,
  HELP_UNAVAILABLE,
  searchArticles,
} from "./registry";
import type { HelpArticle } from "./types";

/** Per-category icon + accent tone (the design tints each topic card). */
const CAT_META: Record<string, { icon: typeof BookOpen; tone: Tone }> = {
  "getting-started": { icon: Rocket, tone: "teal" },
  "people-tree": { icon: Users, tone: "plum" },
  "records-documents": { icon: FileText, tone: "clay" },
  "measurements-labs": { icon: Activity, tone: "ochre" },
  supplements: { icon: Pill, tone: "clay" },
  "nutrition-sleep": { icon: UtensilsCrossed, tone: "sage" },
  exercise: { icon: Dumbbell, tone: "steel" },
  "reminders-calendar": { icon: CalendarDays, tone: "steel" },
  sharing: { icon: Share2, tone: "plum" },
  "privacy-security": { icon: Shield, tone: "sage" },
  "backup-export": { icon: Archive, tone: "ochre" },
  integrations: { icon: Plug, tone: "steel" },
  "settings-account": { icon: Settings, tone: "muted" },
};
const catMeta = (slug: string) => CAT_META[slug] ?? { icon: BookOpen, tone: "teal" as Tone };

// A DOM-only callback keeps the host adapter independent of this package's React types.
type HeadingProps = { headingRef?: (node: HTMLHeadingElement | null) => void };

/**
 * The chrome-agnostic Help Center body. ONE implementation shared by:
 *  • the patient app (web/) — wrapped in AppShell when signed in, a standalone crawlable
 *    layout when signed out;
 *  • the public marketing site — wrapped in the site's SiteLayout.
 * Each host wraps this in a <HelpChromeProvider> supplying auth-awareness, vote handling,
 * and the app deep-link base. Routed at /help and /help/:slug (reads :slug via useParams).
 */
export function HelpCenterView({ headingRef }: HeadingProps) {
  const { slug, "*": wildcard } = useParams();
  const location = useLocation();
  const searchInput = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const normalizedQuery = query.trim().replace(/\s+/g, " ");
  const visible = useArticleVisible();
  // An article about a feature this deployment doesn't ship is hidden everywhere, including
  // by direct URL — otherwise /help/<slug> still documents a page that bounces the reader home.
  const found = getArticle(slug);
  const article = found && visible(found) ? found : undefined;
  const hits = useMemo(
    () => (normalizedQuery ? searchArticles(normalizedQuery).filter((h) => visible(h.article)) : []),
    [normalizedQuery, visible],
  );

  useEffect(() => {
    if (!slug && !wildcard && new URLSearchParams(location.search).get("search") === "1") {
      searchInput.current?.focus();
    }
  }, [slug, wildcard, location.search]);

  // Keep the tab title + description in sync for SEO + bookmarks.
  useEffect(() => {
    document.title = article ? `${article.title} · DossierMD Help` : "Help center · DossierMD";
    return () => {
      document.title = "DossierMD";
    };
  }, [article]);

  // An explicit article URL wins over any leftover search text. Clicking a search result
  // navigates to /help/:slug while `query` still holds the typed string; the old `!query`
  // guard then suppressed the article and stranded the reader on the results list.
  if (slug || wildcard) return article ? <ArticleView article={article} headingRef={headingRef} /> : <NotFound headingRef={headingRef} onRecover={() => setQuery("")} />;

  return (
    <div className="mx-auto max-w-[900px]">
      <h1 ref={headingRef} tabIndex={-1} className="mb-4 font-serif text-[30px] font-semibold leading-none tracking-tight">
        Help center
      </h1>
      <div className="relative mb-5">
        <Search className="pointer-events-none absolute left-4 top-1/2 size-5 -translate-y-1/2 text-ink-3" />
        <Input
          id="help-search"
          ref={searchInput}
          type="search"
          placeholder="Search help articles…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="h-12 border-input pl-12 text-[14px]"
          aria-label="Search help articles"
        />
      </div>

      {normalizedQuery ? (
        <SearchResults query={normalizedQuery} hits={hits.map((h) => h.article)} />
      ) : (
        <Landing />
      )}
    </div>
  );
}

function Landing() {
  const visible = useArticleVisible();
  const popular = ARTICLES.filter(visible).slice(0, 5);
  return (
    <div>
      <div className="mb-5 grid gap-3.5 [grid-template-columns:repeat(auto-fit,minmax(200px,1fr))]">
        {CATEGORIES.map((cat) => {
          // Filtered, so a category whose articles are all about switched-off features
          // disappears rather than showing "0 articles" or linking into nothing.
          const arts = articlesInCategory(cat.slug).filter(visible);
          if (arts.length === 0) return null;
          const { icon: Icon, tone } = catMeta(cat.slug);
          return (
            <Link key={cat.slug} to={`/help/${arts[0].slug}`} className="group">
              <Card className="h-full p-[18px] transition-colors hover:border-primary/40">
                <IconTile tone={tone} size={40}>
                  <Icon />
                </IconTile>
                <p className="mt-3 text-sm font-semibold group-hover:text-primary">{cat.title}</p>
                <p className="mt-0.5 text-[11.5px] font-medium text-muted-foreground">
                  {arts.length} article{arts.length === 1 ? "" : "s"}
                </p>
              </Card>
            </Link>
          );
        })}
      </div>

      <Card className="px-[18px] py-1">
        <SectionLabel className="my-3.5">Featured articles</SectionLabel>
        <DividedList>
          {popular.map((a) => (
            <Link key={a.slug} to={`/help/${a.slug}`}>
              <div className="flex items-center gap-3 py-3 transition-colors hover:opacity-80">
                <FileText className="size-[19px] shrink-0 text-ink-3" />
                <span className="flex-1 text-[13.5px] font-semibold">{a.title}</span>
                <ChevronRight className="size-[19px] shrink-0 text-ink-3" />
              </div>
            </Link>
          ))}
        </DividedList>
      </Card>
    </div>
  );
}

function SearchResults({ query, hits }: { query: string; hits: HelpArticle[] }) {
  return (
    <div>
      <SectionLabel className="mb-3">
        {hits.length} result{hits.length === 1 ? "" : "s"} for “{query}”
      </SectionLabel>
      {hits.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {HELP_NO_MATCHES}
        </p>
      ) : (
        <div className="grid gap-2.5">
          {hits.map((a) => (
            <Link key={a.slug} to={`/help/${a.slug}`}>
              <Card className="p-4 transition-colors hover:border-primary/40">
                <p className="text-sm font-semibold">{a.title}</p>
                <p className="mt-0.5 text-[13px] text-muted-foreground">{a.summary}</p>
                <p className="mt-1.5 text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-3">
                  {getCategory(a.category)?.title}
                </p>
              </Card>
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

function ArticleView({ article, headingRef }: { article: HelpArticle } & HeadingProps) {
  const visible = useArticleVisible();
  const category = getCategory(article.category);
  // Prev/next and related skip hidden articles too, or the reader can page straight into one.
  const siblings = articlesInCategory(article.category).filter(visible);
  const idx = siblings.findIndex((a) => a.slug === article.slug);
  const prev = idx > 0 ? siblings[idx - 1] : undefined;
  const next = idx >= 0 && idx < siblings.length - 1 ? siblings[idx + 1] : undefined;
  const related = (article.related ?? [])
    .map((s) => ARTICLES.find((a) => a.slug === s))
    .filter((a): a is HelpArticle => !!a && visible(a));
  const { Body } = article;

  return (
    <article className="mx-auto min-w-0 max-w-[720px]">
      <Link
        to="/help"
        className="mb-3.5 inline-flex min-h-6 items-center gap-1.5 text-[12.5px] font-semibold text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" /> Help center
      </Link>
      {category && <SectionLabel tone="teal">{category.title}</SectionLabel>}
      <h1 ref={headingRef} tabIndex={-1} className="mt-2 font-serif text-[32px] font-semibold leading-[1.15] tracking-tight">
        {article.title}
      </h1>
      <p className="mb-5 mt-2 text-muted-foreground">{article.summary}</p>

      {/* Article body — plain HTML elements styled here, plus the live HelpLink /
          HelpAction / Callout / Steps building blocks. */}
      <Card className="p-[26px] sm:px-7">
        <div
          className={cn(
            "text-[15px] leading-[1.7] text-foreground",
            "[&_h2]:mt-6 [&_h2]:font-serif [&_h2]:text-lg [&_h2]:font-semibold [&_h2]:tracking-tight",
            "[&_h3]:mt-5 [&_h3]:text-base [&_h3]:font-semibold",
            "[&_p]:mt-3 [&_p]:text-muted-foreground",
            "[&_ul]:mt-3 [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:pl-5 [&_li]:text-muted-foreground",
            "[&_ol]:mt-3 [&_ol]:space-y-1 [&_strong]:font-semibold [&_strong]:text-foreground",
            "[&_code]:rounded [&_code]:bg-muted [&_code]:px-1 [&_code]:py-0.5 [&_code]:text-xs",
          )}
        >
          <Body />
        </div>
      </Card>

      {related.length > 0 && (
        <div className="mt-6">
          <SectionLabel className="mb-2">Related articles</SectionLabel>
          <Card className="px-4 py-1">
            <DividedList>
              {related.map((a) => (
                <Link key={a.slug} to={`/help/${a.slug}`}>
                  <div className="flex items-center gap-3 py-3 transition-colors hover:opacity-80">
                    <FileText className="size-[18px] shrink-0 text-ink-3" />
                    <span className="flex-1 text-[13px] font-semibold">{a.title}</span>
                    <ChevronRight className="size-[18px] shrink-0 text-ink-3" />
                  </div>
                </Link>
              ))}
            </DividedList>
          </Card>
        </div>
      )}

      <div className="mt-8 flex items-center justify-between gap-3 border-t pt-4">
        {prev ? (
          <Link
            to={`/help/${prev.slug}`}
            className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-4" /> {prev.title}
          </Link>
        ) : (
          <span />
        )}
        {next ? (
          <Link
            to={`/help/${next.slug}`}
            className="inline-flex items-center gap-1 text-right text-sm text-muted-foreground hover:text-foreground"
          >
            {next.title} <ArrowRight className="size-4" />
          </Link>
        ) : (
          <span />
        )}
      </div>

      <HelpfulWidget key={article.slug} slug={article.slug} />
    </article>
  );
}

/** "Was this helpful?" row — persists the vote via the injected onVoteArticle (web wires
 *  it to its API; the site omits it, so the reader still gets the local "Thanks"). */
function HelpfulWidget({ slug }: { slug: string }) {
  const { onVoteArticle, showArticleVotes = true } = useHelpChrome();
  const [vote, setVote] = useState<"yes" | "no" | null>(null);
  const cast = (helpful: boolean) => {
    setVote(helpful ? "yes" : "no");
    onVoteArticle?.(slug, helpful);
  };
  if (!showArticleVotes) return null;
  return (
    <div className="mt-5 flex flex-wrap items-center gap-3.5 rounded-2xl bg-muted p-4">
      <span className="text-[13px] font-medium text-muted-foreground">
        {vote ? "Thanks for your feedback." : "Was this helpful?"}
      </span>
      {!vote && (
        <>
          <button
            type="button"
            onClick={() => cast(true)}
            className="inline-flex items-center gap-1.5 rounded-[11px] border border-border bg-card px-3.5 py-2 text-xs font-semibold text-foreground transition-colors hover:border-primary/40"
          >
            <ThumbsUp className="size-4" /> Yes
          </button>
          <button
            type="button"
            onClick={() => cast(false)}
            className="inline-flex items-center gap-1.5 rounded-[11px] border border-border bg-card px-3.5 py-2 text-xs font-semibold text-foreground transition-colors hover:border-primary/40"
          >
            <ThumbsDown className="size-4" /> No
          </button>
        </>
      )}
    </div>
  );
}

// Recovery clears search before browsing/focusing it, matching Android ui/help/HelpScreen.kt
// and iOS Help/HelpScreen.swift. Ordinary article navigation keeps the previous search.
function NotFound({ onRecover, headingRef }: { onRecover: () => void } & HeadingProps) {
  return (
    <div className="mx-auto max-w-[720px]">
      <h1 ref={headingRef} tabIndex={-1} className="font-serif text-2xl font-semibold">{HELP_NOT_FOUND}</h1>
      <p className="mt-2 text-sm text-muted-foreground">
        {HELP_UNAVAILABLE}
      </p>
      <nav aria-label="Help recovery" className="mt-4 flex flex-wrap gap-4">
        <Link to="/help?search=1" onClick={onRecover} className="text-primary hover:underline">{HELP_SEARCH}</Link>
        <Link to="/help" onClick={onRecover} className="text-primary hover:underline">{HELP_BROWSE}</Link>
      </nav>
    </div>
  );
}
