import { readFileSync } from "node:fs";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";
import { articles as careArticles } from "@dossiermd/shared/help/content/care-admin";
import { articles } from "@dossiermd/shared/help/content/privacy-security";
import { articles as recordsArticles } from "@dossiermd/shared/help/content/records-documents";
import { articles as accountArticles } from "@dossiermd/shared/help/content/settings-account";
import { articles as sharingArticles } from "@dossiermd/shared/help/content/sharing";

afterEach(cleanup);

type Phone = "android" | "ios";

/** The phone twins' help registries. iOS splits its registry in two; email-in is in part 1. */
const PHONES: Record<Phone, string[]> = {
  android: ["../../../android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt"],
  ios: ["../../../ios/DossierMD/Help/HelpContent.swift", "../../../ios/DossierMD/Help/HelpContentB.swift"],
};

/** Web lab values wait on Home's Waiting on you; each phone names its own review screen instead
 *  (TWIN comments on both email-in articles). */
const OWN_NAMES: Record<Phone, [web: string, phone: string][]> = {
  android: [["Waiting on you for review", "Review extracted readings"]],
  ios: [["Waiting on you for review", "Extract for review"]],
};

describe("help copy: deleting your data", () => {
  it("explains the choices and limits through the real help route", () => {
    render(
      <MemoryRouter initialEntries={["/help/deleting-your-data"]}>
        <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
          <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
        </HelpChromeProvider>
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Deleting your data" })).toBeTruthy();
    const text = document.body.textContent ?? "";
    for (const phrase of [
      "Delete a family", "Leave a family", "Close your account",
      "Everything stays with the family", "Only my name stays",
      "My name and hereditary conditions stay", "Nothing stays — remove me completely",
      "take a copy", "new owner", "Deleting…", "Deleted",
      "Your account is closed. Deletion finishes within minutes.",
      "Copies you downloaded, and emails already sent, aren't affected.",
      "independent copies", "decides how long its backups are kept", "sex, birth year and deceased status",
      "exact date of birth, blood type and date of death", "Leave shared copies in place",
      "Revoke everything I shared", "Ask your server's operator", "offline snapshots", "in-app notice except for Nothing stays", "family-wide lists and individual records",
    ]) expect(text, phrase).toContain(phrase);
    expect(text).not.toContain("we'll email you when it's done");
  });

  it("explains account closure through the existing help route", () => {
    render(
      <MemoryRouter initialEntries={["/help/close-account"]}>
        <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
          <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
        </HelpChromeProvider>
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Close your account" })).toBeTruthy();
    const text = document.body.textContent ?? "";
    for (const phrase of [
      "preview", "Families where you are the only login are erased",
      "Everything stays with the family", "Only my name stays",
      "My name and hereditary conditions stay", "Nothing stays — remove me completely",
      "last owner", "new-owner picker", "login and credentials are deleted",
      "Your account is closed. Deletion finishes within minutes.",
      "Copies you downloaded, and emails already sent, aren't affected.",
      "independent copies", "decides how long its backups are kept", "sex, birth year and deceased status",
      "exact date of birth, blood type and date of death", "Leave shared copies in place",
      "Revoke everything I shared", "Ask your server's operator", "offline snapshots",
      "in-app notice except for Nothing stays",
      "Your password and two-factor code, if enabled, are required for every account closure.",
    ]) expect(text, phrase).toContain(phrase);
    expect(text).not.toContain("we'll email you when it's done");
  });
});

describe("help copy: filing an email into your records", () => {
  it("says the Inbox also adds appointments and medications when you file", () => {
    render(
      <MemoryRouter initialEntries={["/help/email-in"]}>
        <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
          <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
        </HelpChromeProvider>
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Forward emails into DossierMD" })).toBeTruthy();
    expect(document.body.textContent).toContain(
      "You can also add an appointment, a new medication or a medication change from the same screen — it's saved when you file.",
    );
  });

  it("tells the Insurance reader a forwarded bill can become an expense or a claim", () => {
    render(
      <MemoryRouter initialEntries={["/help/insurance-wallet"]}>
        <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
          <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
        </HelpChromeProvider>
      </MemoryRouter>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "Track insurance policies & renewals" })).toBeTruthy();
    expect(document.body.textContent).toContain(
      "Forwarded a bill, receipt or an explanation of benefits to your Inbox? Add it as an expense or a claim when you file it, and the file stays attached.",
    );
  });
});

const findArticle = (slug: string) =>
  [...articles, ...accountArticles, ...recordsArticles, ...careArticles, ...sharingArticles].find((a) => a.slug === slug);

/** One phone's source for `slug`: the text of its `HelpArticle(` call. */
function nativeArticle(phone: Phone, slug: string): string | undefined {
  return PHONES[phone]
    .flatMap((file) => readFileSync(new URL(file, import.meta.url), "utf8").split(/HelpArticle\(/))
    .find((part) => /slug\s*[=:]\s*"([^"\\]+)"/.exec(part)?.[1] === slug);
}

/** A phone article's string literals in order, wrapped prose joined; `button` marks an action's
 *  label. Route constants aren't strings. */
function literals(source: string): { button: boolean; text: string }[] {
  return [...source.matchAll(/(Action\(\s*)?("(?:[^"\\]|\\.)*"(?:\s*\+\s*"(?:[^"\\]|\\.)*")*)/g)].map((match) => ({
    button: match[1] !== undefined,
    text: [...match[2].matchAll(/"(?:[^"\\]|\\.)*"/g)].map((literal) => JSON.parse(literal[0]) as string).join(""),
  }));
}

/** From the body's first block on: header strings (title, summary, keywords) precede it. */
const bodyFrom = <T extends { text: string }>(strings: T[], first: string) =>
  strings.slice(strings.findIndex((s) => s.text === first));

const renderBody = (slug: string) => {
  const article = findArticle(slug);
  expect(article).toBeDefined();
  const Body = article!.Body;
  return render(<MemoryRouter><Body /></MemoryRouter>).container;
};
const textOf = (el: Element | null) => (el?.textContent ?? "").replace(/\s+/g, " ").trim();

/** The strict rule: every visible web block — paragraph, heading, list item AND action button —
 *  is the next string of each phone's article, in order. */
function strictBlocks(slug: string): string[] {
  return [...renderBody(slug).querySelectorAll("p, h2, li, a")].map(textOf);
}
const strictPhoneBody = (source: string, blocks: string[]) =>
  bodyFrom(literals(source), blocks[0]).map((s) => s.text);

describe("help copy: phone twins", () => {
  // The articles pinned before Email in could add records: one rule, buttons included.
  it.each(["deleting-your-data", "close-account"])(
    "keeps every visible %s article block, action buttons included, identical and in order on both phones",
    (slug) => {
      const blocks = strictBlocks(slug);
      for (const phone of ["android", "ios"] as const) {
        const source = nativeArticle(phone, slug);
        expect(source, phone).toBeDefined();
        expect(strictPhoneBody(source!, blocks), phone).toEqual(blocks);
        expect(literals(source!).map((s) => s.text), phone).toContain(findArticle(slug)!.title);
        expect(literals(source!).map((s) => s.text), phone).toContain(findArticle(slug)!.summary);
      }
    },
  );

  it("catches a phone action button that moved, was added or was removed", () => {
    const slug = "deleting-your-data";
    const blocks = strictBlocks(slug);
    const source = nativeArticle("android", slug)!;
    expect(strictPhoneBody(source, blocks)).toEqual(blocks);
    const yourData = 'Block.Action("Open Your data", HelpRoutes.YOUR_DATA, outline = true),';
    const settings = 'Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),';
    const mutations: Record<string, string> = {
      moved: source.replace(yourData, "@").replace(settings, yourData).replace("@", settings),
      added: source.replace(settings, `${settings} Block.Action("Open Help", HelpRoutes.HELP, outline = true),`),
      removed: source.replace(settings, ""),
    };
    for (const [change, mutated] of Object.entries(mutations)) {
      expect(mutated, change).not.toBe(source);
      expect(strictPhoneBody(mutated, blocks), change).not.toEqual(blocks);
    }
  });

  // Email in, Insurance, the two connection articles and emergency access: the web links words inline where the phones show buttons, so an
  // inline link is part of its sentence. Every block of prose is still identical and in order; the
  // phones' buttons match each other, and the web's own buttons are among them in its order.
  it.each(["email-in", "insurance-wallet", "connect-families", "link-relatives", "break-glass"])(
    "keeps every visible %s article block identical to both phone twins",
    (slug) => {
      // A step reads without its number, and a list item's paragraph is the item.
      const blocks: string[] = [];
      const webButtons: string[] = [];
      for (const el of renderBody(slug).querySelectorAll("p, h2, li, a")) {
        if (el.matches("li p, p a, li a")) continue;
        if (el.matches("a")) webButtons.push(textOf(el));
        else blocks.push(textOf(el.matches("ol > li") ? el.lastElementChild : el));
      }
      const buttons = {} as Record<Phone, string[]>;
      for (const phone of ["android", "ios"] as const) {
        const source = nativeArticle(phone, slug);
        expect(source, phone).toBeDefined();
        const strings = literals(source!);
        const expected = blocks.map((block) =>
          OWN_NAMES[phone].reduce((text, [web, own]) => text.replace(web, own), block));
        const body = bodyFrom(strings, expected[0]);
        expect(body.filter((s) => !s.button).map((s) => s.text), phone).toEqual(expected);
        expect(strings.map((s) => s.text), phone).toContain(findArticle(slug)!.title);
        expect(strings.map((s) => s.text), phone).toContain(findArticle(slug)!.summary);
        buttons[phone] = body.filter((s) => s.button).map((s) => s.text);
      }
      expect(buttons.android).toEqual(buttons.ios);
      expect(buttons.android.filter((label) => webButtons.includes(label))).toEqual(webButtons);
    },
  );
});
