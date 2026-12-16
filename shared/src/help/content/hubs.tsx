import { HubCopy } from "../../hubCopy";
import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "build-your-own-hub",
    category: "hubs",
    title: "Build your own hub",
    summary:
      "Put the numbers, charts and panels that matter for a condition — or a goal — on one page, in the order you want.",
    keywords: ["hub", "dashboard", "customize", "tile", "condition", "template", "layout", "overlay"],
    appRoute: "/hubs",
    related: ["reading-a-correlation", "sharing-a-hub"],
    Body: () => (
      <>
        <p>
          A <strong>hub</strong> is one page about one thing that matters to you: a condition like type 2 diabetes,
          or a goal like marathon training.
        </p>
        <p>{HubCopy.helpTemplates}</p>
        <p>{HubCopy.helpBuilder}</p>
        <h2>Change a hub when building is available</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/hubs">Condition hubs</HelpLink> and pick a hub, then choose <strong>Customize</strong>.
            </p>,
            <p>
              Choose <strong>Add tile</strong>. Pick what it shows — a number, a chart, adherence, a lab trend, sleep,
              mood, appointments, a note, or one of the condition panels.
            </p>,
            <p>Pick the series and settings. The tile shows a live preview before you add it.</p>,
            <p>
              Drag tiles to reorder them (or use <strong>Move up</strong> / <strong>Move down</strong>), pick a size,
              then choose <strong>Save</strong>.
            </p>,
          ]}
        </Steps>
        <h2>Look for patterns</h2>
        <p>
          <strong>Analysis</strong> tiles put series side by side: an <em>overlay chart</em> puts up to four series
          on one time axis, a <em>correlation</em> pairs two series day by day, and <em>compare periods</em> sets two
          windows against each other — including before and after a medication change.
        </p>
        <Callout kind="note">
          <p>
            A tile says so when there isn't enough data yet ("Not enough overlapping days yet — 9 of 14"), instead of
            showing a number that could mislead. Anyone with view-only access sees the hub but can't change it.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/hubs">Open Condition hubs</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "reading-a-correlation",
    category: "hubs",
    title: "Reading a correlation",
    summary: "What a correlation tile's link, r, confidence interval and day count mean — and what they don't.",
    keywords: ["correlation", "r", "pearson", "confidence interval", "association", "pattern", "link"],
    appRoute: "/hubs",
    related: ["build-your-own-hub"],
    Body: () => (
      <>
        <p>
          A correlation tile pairs two series <strong>day by day</strong> — for example each night's sleep with the
          next day's mood — and draws one dot per day that has both.
        </p>
        <h2>What the numbers mean</h2>
        <ul>
          <li>
            <strong>r</strong> runs from −1 to 1. Near 0 means the two don't move together; the sign says whether
            they rise together (positive) or one rises as the other falls (negative).
          </li>
          <li>
            The label reads <em>weak</em> (|r| from 0.1), <em>moderate</em> (from 0.3) or <em>strong</em> (from
            0.5). When the 95% confidence interval crosses zero, the tile says <strong>No clear link</strong> —
            the pattern could be chance.
          </li>
          <li>
            It needs at least <strong>14 paired days</strong>. Days are counted in your local time when the data
            allows, otherwise in UTC — the tile tells you which.
          </li>
        </ul>
        <Callout kind="warning">
          <p>
            <strong>An association, not a cause.</strong> Two things moving together doesn't mean one causes the
            other. Don't change a treatment because of a correlation — talk it through with your clinician.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "sharing-a-hub",
    category: "hubs",
    title: "Sharing a hub with your clinician",
    summary: "Send a clinician a temporary, password-protected link to one hub — or print it for an appointment.",
    keywords: ["share", "clinician", "doctor", "link", "print", "appointment", "hub", "password"],
    appRoute: "/hubs",
    related: ["build-your-own-hub"],
    Body: () => (
      <>
        <p>
          Open a hub and choose <strong>Share</strong>. You get a link a clinician can open without an account. It
          shows that hub over the window you're looking at, with the numbers kept live until the link expires.
        </p>
        <Steps>
          {[
            <p>Pick how long the link lasts, and optionally who to email it to.</p>,
            <p>
              Keep <strong>Password protect</strong> on (the default) and send the password separately.
            </p>,
            <p>
              Check <strong>Left out of the shared view</strong> before you create the link.
            </p>,
          ]}
        </Steps>
        <h2>What is never shared</h2>
        <p>
          Journals are never shared, and anything you've marked private is left out. A hub linked to a condition you've
          marked private can't be shared at all — its title could name the condition.
        </p>
        <Callout kind="note">
          <p>
            On the web, <strong>Print</strong> gives you exactly what the link would show, ready to save as a PDF. Revoke
            a link at any time from <HelpLink to="/settings">Settings → Sharing &amp; access</HelpLink>.
          </p>
        </Callout>
      </>
    ),
  },
];
