import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, MemoryRouter, Route, RouterProvider, Routes } from "react-router-dom";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";
import { ARTICLES, getArticle, rankHelpArticles, searchArticles, type HelpArticle } from "@dossiermd/shared/help";

// HELP_SEARCH_VECTORS_V1_BEGIN
const HELP_SEARCH_VECTORS_V1 = String.raw`{
  "version": 1,
  "category": {"slug": "care", "title": "Care plans"},
  "articles": [
    {"slug": "report", "title": "Doctor report", "summary": "", "keywords": ["share with doctor", "doctor report"]},
    {"slug": "document", "title": "Share a document with a doctor", "summary": "", "keywords": []},
    {"slug": "z", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "a", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "b", "title": "Beta guide", "summary": "needle", "keywords": []},
    {"slug": "phrase", "title": "Needle guide", "summary": "", "keywords": []}
  ],
  "cases": [
    {"query": "", "slugs": []},
    {"query": " \n\t ", "slugs": []},
    {"query": "share with doctor", "slugs": ["report", "document"]},
    {"query": "doctor report", "slugs": ["report"]},
    {"query": "doctor nonexistent", "slugs": []},
    {"query": " NEEDLE   guide ", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "needle needle guide", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "care needle", "slugs": ["phrase", "a", "z", "b"]}
  ]
}`;
// HELP_SEARCH_VECTORS_V1_END

const searchVectors = JSON.parse(HELP_SEARCH_VECTORS_V1) as {
  category: { slug: string; title: string };
  articles: { slug: string; title: string; summary: string; keywords: string[] }[];
  cases: { query: string; slugs: string[] }[];
};

/**
 * The help center must not document a feature this deployment doesn't ship. Six features
 * ship switched off (app/services/feature_flags.py KNOWN_FLAGS + an earlier migration), and their
 * help articles used to remain readable with "Go to X" buttons that the route guard then
 * bounced silently home.
 *
 * `isRouteEnabled` is the seam: the shared package stays ignorant of flag keys, and the host
 * (web/src/pages/HelpCenter.tsx) supplies the predicate from its nav registry.
 */
function renderHelp(path: string, isRouteEnabled?: (route: string) => boolean, showArticleVotes?: boolean) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "", isRouteEnabled, showArticleVotes }}>
        <Routes>
          <Route path="/help" element={<HelpCenterView />} />
          <Route path="/help/:slug" element={<HelpCenterView />} />
          <Route path="/help/*" element={<HelpCenterView />} />
          <Route path="/developer" element={<p>Developer destination</p>} />
        </Routes>
      </HelpChromeProvider>
    </MemoryRouter>,
  );
}

const hideGenetics = (route: string) => route !== "/genetics";

afterEach(cleanup);

it("links the API help article to the web Developer page", () => {
  renderHelp("/help/using-the-api");
  fireEvent.click(screen.getByRole("button", { name: "Open developer settings" }));
  expect(screen.getByText("Developer destination")).toBeTruthy();
});

describe("help center feature gating", () => {
  it("shows an article about an enabled feature", () => {
    renderHelp("/help/genetics");
    expect(screen.getByText("Record genetic test results")).toBeTruthy();
  });

  it("hides an article about a switched-off feature even by direct URL", () => {
    // The strongest property: /help/genetics is a public URL a search engine or bookmark can
    // reach, so filtering only the listings would leave the article readable.
    renderHelp("/help/genetics", hideGenetics);
    expect(screen.queryByText("Record genetic test results")).toBeNull();
  });

  it("keeps articles about features that are still on", () => {
    // Guard against an over-broad predicate wiping the whole help center.
    renderHelp("/help/record-conditions", hideGenetics);
    expect(screen.queryByText("Record genetic test results")).toBeNull();
    expect(document.body.textContent).toContain("condition");
  });

  it("shows every article when the host supplies no predicate", () => {
    // The marketing site and logged-out readers pass nothing — everything stays visible.
    renderHelp("/help/genetics", undefined);
    expect(screen.getByText("Record genetic test results")).toBeTruthy();
  });
});

describe("help article votes", () => {
  // Votes go to the operators of a hosted service; the host hides the row when the server
  // takes none (the `feedback` flag is off or absent, as on a self-hosted core).
  it("shows the row by default and hides it when the host says so", () => {
    renderHelp("/help/record-conditions");
    expect(screen.getByText("Was this helpful?")).toBeTruthy();
    cleanup();
    renderHelp("/help/record-conditions", undefined, false);
    expect(screen.queryByText("Was this helpful?")).toBeNull();
  });
});

describe("hub help", () => {
  it("documents building, correlations and sharing", () => {
    renderHelp("/help/build-your-own-hub");
    expect(screen.getByText("Build your own hub")).toBeTruthy();
    cleanup();
    renderHelp("/help/reading-a-correlation");
    expect(screen.getAllByText(/An association, not a cause/).length).toBeGreaterThan(0);
    cleanup();
    renderHelp("/help/sharing-a-hub");
    expect(screen.getByText("Sharing a hub with your clinician")).toBeTruthy();
  });

  it("hides them where condition hubs are switched off", () => {
    renderHelp("/help/build-your-own-hub", (route) => route !== "/hubs");
    expect(screen.queryByText("Build your own hub")).toBeNull();
  });
});

const referenceCopy = "The API reference is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/.";
it("pins the shared API help sentence and static destination", () => {
  const { container } = renderHelp("/help/using-the-api");
  expect(container.textContent).toContain(referenceCopy);
  expect(container.textContent).not.toContain("interactive reference lives");
  const link = screen.getByRole("link", { name: "API reference" });
  expect(link.getAttribute("href")).toBe("https://docs.dossiermd.com/reference/api/dossiermd-api");
});

it("uses the same resolver for explicitly enabled direct-development help", () => {
  render(<MemoryRouter initialEntries={["/help/using-the-api"]}>
    <HelpChromeProvider value={{ isAuthenticated: true, apiReference: { backendBase: "http://localhost:7400/", developmentDocs: true } }}>
      <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
    </HelpChromeProvider>
  </MemoryRouter>);
  expect(screen.getByRole("link", { name: "API reference" }).getAttribute("href")).toBe("http://localhost:7400/api/v1/docs");
});

it("keeps hub help conditional on builder availability and supported conditions", () => {
  renderHelp("/help/build-your-own-hub");
  expect(screen.getByText("When dashboard building is available and you can edit this person's records, you can start from a condition template or customize the available tiles.")).toBeTruthy();
  expect(screen.getByText("Supported ongoing conditions can provide a dashboard from a template.")).toBeTruthy();
  expect(document.body.textContent).not.toContain("gives you its hub straight away");
});

describe("AND help search and deterministic ranking", () => {
  const category = { ...searchVectors.category, description: "" };
  const articles: HelpArticle[] = searchVectors.articles.map((a) => ({
    ...a, category: category.slug, Body: () => null,
  }));
  const rank = (query: string, input = articles, limit = 20) =>
    rankHelpArticles(query, input, [category], limit).map((h) => h.article.slug);

  it.each(searchVectors.cases)("ranks literal vector $query", ({ query, slugs }) => {
    expect(rank(query)).toEqual(slugs);
    expect(rank(query, [...articles].reverse())).toEqual(slugs);
  });

  it("applies limits after sorting and accepts nonpositive limits", () => {
    expect(rank("needle guide", articles, 2)).toEqual(["phrase", "a"]);
    expect(rank("needle", articles, 0)).toEqual([]);
    expect(rank("needle", articles, -1)).toEqual([]);
  });

  it("ranks title phrases above aliases and higher weighted nonphrase matches", () => {
    const input = [
      { ...articles[0], slug: "weighted", title: "Doctor guide report", summary: "doctor report", keywords: ["doctor report"] },
      { ...articles[0], slug: "alias", title: "Guide", summary: "", keywords: ["doctor report"] },
      { ...articles[0], slug: "literal", title: "Doctor report", keywords: [] },
    ];
    expect(rank("doctor report", input)).toEqual(["literal", "weighted", "alias"]);
  });

  it("allows each field to satisfy a term but requires every term", () => {
    const input = [{ ...articles[0], title: "Title", summary: "Summary", keywords: ["Keyword"] }];
    for (const query of ["title", "summary", "keyword", "care", "title summary keyword care"]) {
      expect(rank(query, input)).toEqual(["report"]);
      expect(rank(`${query} missing`, input)).toEqual([]);
    }
  });

  it("uses ordinal titles without accent folding", () => {
    const input = [
      { ...articles[2], slug: "o", title: "øclair" },
      { ...articles[2], slug: "e", title: "éclair" },
    ];
    expect(rank("needle", input)).toEqual(["e", "o"]);
    expect(rank("eclair", input)).toEqual([]);
  });

  it("ranks the real doctor intent first with no OR fallback", () => {
    expect(searchArticles("share with doctor")[0].article.slug).toBe("physician-report");
    expect(searchArticles("doctor report")[0].article.slug).toBe("physician-report");
    expect(searchArticles("doctor nonexistentword")).toEqual([]);
  });
});

describe("help search and recovery controls", () => {
  it("shows the report first in the real search input", () => {
    renderHelp("/help");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "share with doctor" } });
    expect(screen.getAllByRole("link")[0].getAttribute("href")).toBe("/help/physician-report");
  });

  it("browses on whitespace and explains an AND query with no matches", () => {
    renderHelp("/help");
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: " \n\t " } });
    expect(screen.getByText("Featured articles")).toBeTruthy();
    fireEvent.change(input, { target: { value: "doctor nonexistentword" } });
    expect(screen.getByText("No articles match all those words. Try fewer words or browse a topic.")).toBeTruthy();
  });

  it.each(["/help/no-such-article", "/help/welcome/extra"])("recovers %s into focused search", (path) => {
    renderHelp(path);
    expect(screen.getByRole("heading", { name: "Article not found" })).toBeTruthy();
    expect(screen.getByText("This help article is unavailable.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Browse help" }).getAttribute("href")).toBe("/help");
    fireEvent.click(screen.getByRole("link", { name: "Search help" }));
    expect(document.activeElement).toBe(screen.getByRole("searchbox"));
  });

  it("focuses direct search links and browses from recovery", () => {
    renderHelp("/help?search=1");
    expect(document.activeElement).toBe(screen.getByRole("searchbox"));
    cleanup();
    renderHelp("/help/no-such-article");
    fireEvent.click(screen.getByRole("link", { name: "Browse help" }));
    expect(screen.getByText("Featured articles")).toBeTruthy();
  });

  it.each([
    ["/help/no-such-article", "Browse help"],
    ["/help/welcome/extra", "Browse help"],
    ["/help/no-such-article", "Search help"],
    ["/help/welcome/extra", "Search help"],
  ])("clears a previous query when recovering %s with %s", async (path, action) => {
    const router = createMemoryRouter([
      { path: "/help", element: <HelpCenterView /> },
      { path: "/help/:slug", element: <HelpCenterView /> },
      { path: "/help/*", element: <HelpCenterView /> },
    ], { initialEntries: ["/help"] });
    render(<HelpChromeProvider value={{ isAuthenticated: true }}>
      <RouterProvider router={router} />
    </HelpChromeProvider>);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "doctor report" } });
    expect(screen.getAllByRole("link")[0].getAttribute("href")).toBe("/help/physician-report");
    await act(() => router.navigate(path));
    expect(screen.getByRole("heading", { name: "Article not found" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: action }));
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("");
    expect(screen.getByText("Featured articles")).toBeTruthy();
    expect(router.state.location.pathname).toBe("/help");
    expect(router.state.location.search).toBe(action === "Search help" ? "?search=1" : "");
    if (action === "Search help") expect(document.activeElement).toBe(screen.getByRole("searchbox"));
  });

  it("recomputes search visibility when feature policy changes", () => {
    const view = (enabled: boolean) => (
      <MemoryRouter initialEntries={["/help"]}>
        <HelpChromeProvider value={{ isAuthenticated: true, isRouteEnabled: (route) => enabled || route !== "/genetics" }}>
          <Routes><Route path="/help" element={<HelpCenterView />} /></Routes>
        </HelpChromeProvider>
      </MemoryRouter>
    );
    const { rerender } = render(view(true));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "genetic test" } });
    expect(screen.getByRole("link", { name: /Record genetic test results/ })).toBeTruthy();
    rerender(view(false));
    expect(screen.queryByRole("link", { name: /Record genetic test results/ })).toBeNull();
  });
});

// The physician-report article names all three entry points, the four steps,
// separate password delivery and the four access distinctions — byte-identical on the phones,
// whose one sanctioned difference is the renderer hold sentence.
describe("physician-report help", () => {
  const STEPS = [
    "Person: choose who the report is about.",
    "Sections: tick what to include, and set how long the link stays valid.",
    "Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.",
    "Delivery: create a protected link, print or save a PDF, or email the link to a care-team contact.",
  ];
  const PASSWORD = "The email contains the link only. Send the password separately, by a text or a call.";
  const KINDS = [
    "Reports: Choose parts of one person’s record to show a doctor, as a protected link or a printed copy.",
    "Connections: Connect separate family accounts to share the records and family-history details you choose.",
    "Users and logins: Give someone their own sign-in to this family’s records, with the role you choose.",
    "Scheduled reports: Send a fresh protected report link automatically; each link remains active until it expires or you revoke it.",
  ];
  const NATIVE_HOLD = "Use the web app to review and share this report. You can still manage existing links here.";
  const SUMMARY = "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page.";

  it("names the three entry points, the steps and separate password delivery", () => {
    renderHelp("/help/physician-report");
    const text = (document.body.textContent ?? "").replace(/\s+/g, " ");
    expect(text).toContain("Start from any of three places: Reports, Sharing & access, or a person's page.");
    expect(text).toContain('Each one opens the same "Share with a doctor" steps.');
    let last = -1;
    for (const step of STEPS) {
      const at = text.indexOf(step);
      expect(at, step).toBeGreaterThan(last);
      last = at;
    }
    expect(text).toContain(PASSWORD);
    for (const kind of KINDS) expect(text, kind).toContain(kind);
    expect(text).toContain("Use the web app to review and share it; you can still manage existing links in the apps.");
    expect(text).not.toContain("Share with physician");
    expect(text).not.toContain(NATIVE_HOLD);
  });

  it.each([
    ["android", "../../../android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt"],
    ["ios", "../../../ios/DossierMD/Help/HelpContentB.swift"],
  ])("mirrors the article on %s with the native hold", (_phone, file) => {
    const source = readFileSync(new URL(file, import.meta.url), "utf8");
    const article = source.slice(source.indexOf('"physician-report"'), source.indexOf('"auto-share"'));
    for (const literal of [...STEPS, PASSWORD, ...KINDS, NATIVE_HOLD, SUMMARY]) {
      expect(article, literal).toContain(`"${literal}"`);
    }
    expect(article).not.toContain("Share with physician");
    expect(article).not.toContain("Share with a physician\\\"");
  });
});

describe("related articles", () => {
  it("names only articles that exist", () => {
    const missing = ARTICLES.flatMap((a) => (a.related ?? []).filter((slug) => !getArticle(slug)).map((slug) => `${a.slug} -> ${slug}`));
    expect(missing).toEqual([]);
  });
});
