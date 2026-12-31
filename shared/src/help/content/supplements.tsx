import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "build-stack",
    category: "supplements",
    title: "Build your supplement stack",
    summary: "Add the vitamins and supplements you take, with dose, schedule, dose times and optional reminders.",
    keywords: [
      "supplement",
      "stack",
      "vitamin",
      "add",
      "dose",
      "frequency",
      "schedule",
      "specific days",
      "cycle",
      "dose times",
      "catalog",
      "custom",
      "with food",
      "regimen",
    ],
    appRoute: "/supplements",
    related: ["log-doses", "supplement-reminders", "adherence"],
    Body: () => (
      <>
        <p>
          Your <strong>stack</strong> is the list of vitamins, minerals and supplements you take
          regularly. Building it lets you log doses, get reminders, and review how consistent you've
          been over time. Names and doses are encrypted, like the rest of your health data.
        </p>
        <ActionRow>
          <HelpAction to="/supplements" intent="add-supplement">
            Add a supplement
          </HelpAction>
        </ActionRow>
        <h2>Adding one</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/supplements">Supplements</HelpLink> page, open
              <strong> Add supplement</strong>. Either <strong>Search</strong> the catalog of common
              supplements (which pre-fills the name, dose and form) or use the
              <strong> Custom</strong> tab to type your own.
            </p>,
            <p>
              Set the <strong>dose</strong> and unit (mg, IU, mcg, …), then choose
              <strong> how often</strong> you take it: <strong>Every day</strong>,
              <strong> Specific days</strong> (for example Monday, Wednesday and Friday, or every
              other week), <strong>Every few days</strong>, <strong>Monthly</strong> (on a day from
              1 to 28), an <strong>On/off cycle</strong> (for example 21 days on, 7 off), or
              <strong> As needed</strong>.
            </p>,
            <p>
              Under <strong>Times</strong>, add one row per dose — up to 12 a day. Each row has a
              clock time and an optional label such as <strong>With breakfast</strong> or
              <strong> At bedtime</strong>; picking a label fills in a typical time you can change.
              Quick picks set common patterns (Once a day, Twice a day, With meals, …), and
              <strong> Every few hours…</strong> spaces doses evenly between two times.
            </p>,
            <p>
              Choose a <strong>food relationship</strong> under "Food" — with food, on an empty
              stomach, before food, after food, or with water.
            </p>,
            <p>
              Optionally turn on <strong>Remind me at these times</strong>. The summary line under
              the schedule (for example "Mon, Wed, Fri · 08:00") shows what you've set before you
              save it to your stack.
            </p>,
          ]}
        </Steps>
        <Callout kind="tip">
          <p>
            Tick <strong>Save to my supplements for next time</strong> on the Custom tab to keep a
            supplement in your personal catalog, so adding it again later is one tap.
          </p>
        </Callout>
        <p>
          Tracking for someone else? If your family has more than one person, use the person selector
          at the top of the page to switch whose stack you're editing. Open any item's menu to
          <strong> edit</strong>, <strong>deactivate</strong> (keeps the history but stops reminders;
          reactivating it turns them back on), or <strong>delete</strong> it.
        </p>
      </>
    ),
  },
  {
    slug: "log-doses",
    category: "supplements",
    title: "Log doses and catch up",
    summary: "Tap Log dose once per dose; remove a dose from its chip; and backfill missed days with one tap.",
    keywords: [
      "log",
      "dose",
      "taken",
      "track",
      "backfill",
      "catch up",
      "missed",
      "history",
      "undo",
      "remove",
      "supply",
      "refill",
      "running low",
    ],
    appRoute: "/supplements",
    related: ["build-stack", "supplement-reminders", "adherence"],
    Body: () => (
      <>
        <p>
          Logging is <strong>additive</strong>: every time you take a dose, tap
          <strong> Log dose</strong> once. It never caps or replaces — three taps means three doses.
          Each logged dose is kept as a separate entry, whether your schedule is once a day or several times.
        </p>
        <h2>Today</h2>
        <ul>
          <li>
            Each dose you log today appears as a small <strong>chip</strong> showing the time it was
            taken. To undo one, click the <strong>✕</strong> on its chip — that removes just that one
            dose.
          </li>
          <li>
            The progress text (e.g. "1/2 today") only <strong>shows where you are</strong> against
            the doses your schedule expects today. It turns green and adds a check once the target is
            met, but it never stops you logging more. On a day your schedule skips it says
            <strong> Not due today</strong>. Both go by the date in the schedule's time zone — the
            same day its reminders use.
          </li>
          <li>
            From anywhere in the app, <strong>Quick add → Log a dose</strong> lists the medications
            and supplements the person you're viewing already tracks — pick one to log a dose of it.
          </li>
          <li>
            Took it at an odd time, or want a precise timestamp? Use <strong>Earlier…</strong> to log
            a dose at a chosen past date and time.
          </li>
        </ul>
        <h2>Catching up after you forgot</h2>
        <p>
          Open <strong>Intake history</strong> on a supplement to see a 30-day dot strip — one square
          per day, filled when a dose was logged. The strip is
          <strong> click-to-backfill</strong>:
        </p>
        <Steps>
          {[
            <p>
              Tap a <strong>missed past day</strong> (an empty square) to log a dose dated to that
              day.
            </p>,
            <p>
              Tap a <strong>logged day</strong> (a filled square) to remove a dose from it.
            </p>,
          ]}
        </Steps>
        <Callout kind="tip">
          <p>
            Forgot to log for a few days? Just tap each missed square — one tap per day brings your
            record up to date in seconds.
          </p>
        </Callout>
        <h2>Tracking your supply</h2>
        <p>
          When you add or edit a medication or supplement, open <strong>Track supply</strong> and
          turn on <strong>Track how much I have</strong>. Enter how many you have now and how much
          each dose uses. Doses you log for that item count against your supply, so its card shows
          how much is left and, for something you take on a schedule, roughly when it will run out.
        </p>
        <ul>
          <li>
            Tap <strong>Refilled</strong> when you get more, then enter or confirm how much it added.
          </li>
          <li>
            Tap <strong>Count…</strong> to enter exactly how many you have. A count replaces the
            running total.
          </li>
          <li>
            A dose logged with a different amount, such as 250 mg when the usual dose is 500 mg,
            counts as half a dose. If the amount can't be read, the dose counts in full. Doses on a
            person's Doses card aren't linked to an item, so they don't count.
          </li>
          <li>
            <strong>Supply history</strong> lists your counts, refills and changes to how much a dose
            uses, each in the unit it was recorded in. You can remove the latest count, or a refill
            added after it. A count entered when you changed the unit can't be removed.
          </li>
        </ul>
        <p>
          The card says <strong>Running low</strong> when 7 days or fewer are left or, for something
          you take as needed, when 5 doses' worth or fewer are left. You can change either number.
          Your doses card on Home also lists your items that are running low or have run out. An item
          you keep private gets no alert, but its own card still says when it's running low. Other
          items also get an alert in the notifications bell, and on Android a phone notification.
          The app checks for these when you open it, and alerts never arrive overnight.
        </p>
        <ActionRow>
          <HelpAction to="/supplements" variant="outline">
            Open your stack
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "supplement-reminders",
    category: "supplements",
    title: "Supplement reminders",
    summary: "One reminder per dose time, on the days your schedule says, at that clock time in the schedule's time zone.",
    keywords: [
      "reminder",
      "notification",
      "remind",
      "calendar",
      "twice daily",
      "schedule",
      "nudge",
      "time",
      "clock time",
      "time zone",
    ],
    appRoute: "/supplements",
    related: ["log-doses", "adherence", "build-stack"],
    Body: () => (
      <>
        <p>
          When you turn on <strong>Remind me at these times</strong> for a supplement, DossierMD
          creates one recurring reminder <strong>per dose time</strong>, on the days your schedule
          says — every day, specific weekdays, every few days, monthly, or the "on" days of a cycle. A
          twice-daily supplement can nudge you at, say, 08:00 and 20:00. Every dose needs a time
          while reminders are on.
        </p>
        <h2>Reminders arrive at their clock time</h2>
        <p>
          Dose times are clock times in <strong>the schedule's time zone</strong>. A new schedule
          takes yours — the one set in Settings → Profile, or your device's if you haven't set one —
          and keeps it: editing the item later, on any device or by anyone in your family, doesn't
          move its reminders. The schedule editor shows which zone the times are in. If you
          have moved, tap <strong>Use … time</strong> there and save: the times stay the same, on
          your clock, for everyone who gets the reminders. Doses you already logged keep their day, so
          check which of today's are marked as taken. An 08:00
          reminder appears around 08:00 there — never earlier in the day.
        </p>
        <Callout kind="note">
          <p>
            Reminders set up before dose schedules existed show up at the start of their day instead.
            Open the item and save it once to give them their clock time.
          </p>
        </Callout>
        <h2>Where reminders show up</h2>
        <ul>
          <li>
            On the <HelpLink to="/calendar">calendar</HelpLink>, alongside appointments and other
            events.
          </li>
          <li>
            On the <HelpLink to="/reminders">Reminders</HelpLink> tab.
          </li>
          <li>
            In your <strong>notifications</strong> (the bell in the header), when a reminder comes
            due.
          </li>
        </ul>
        <h2>Reminders and logging are decoupled</h2>
        <p>
          A reminder is just a prompt — it doesn't record anything by itself. Each
          <strong> dose you log</strong> clears that day's earliest reminder, so a dose you've
          already taken isn't reminded again. You can also mark a supplement reminder done straight from the
          calendar, which logs a dose for that day.
        </p>
        <Callout kind="note">
          <p>
            Changing the schedule or its times <strong>replaces</strong> the whole set of reminders,
            and turning reminders off clears them. Deactivating an item stops its reminders;
            reactivating it turns them back on. Edit the supplement to adjust them any time.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/supplements" intent="add-supplement">
            Add a supplement
          </HelpAction>
          <HelpLink to="/reminders">View all reminders</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "adherence",
    category: "supplements",
    title: "Adherence review",
    summary: "A 30-day, schedule-aware percentage shows how consistently you've taken each supplement.",
    keywords: [
      "adherence",
      "consistency",
      "percentage",
      "30 days",
      "compliance",
      "review",
      "history",
      "twice daily",
      "schedule",
    ],
    appRoute: "/supplements",
    related: ["log-doses", "supplement-reminders"],
    Body: () => (
      <>
        <p>
          Each active supplement shows a <strong>30-day adherence</strong> bar and percentage — how
          consistently you've taken it over the last month. The colour shifts from red to amber to
          green to help you review the proportion of scheduled doses recorded.
        </p>
        <h2>How it's calculated</h2>
        <ul>
          <li>
            It's <strong>schedule-aware</strong>: the target is the doses your schedule expects on
            each day. A twice-daily supplement needs <strong>two doses a day</strong> to reach 100%,
            not one, and days your schedule skips — the days between Monday, Wednesday and Friday
            doses, or the off days of a cycle — don't count against you.
          </li>
          <li>
            A <strong>new supplement isn't penalised</strong> for days before it started — only the
            days it was actually active count toward the total. Days it was paused don't count either.
          </li>
          <li>
            A dose <strong>still due today</strong> doesn't count as missed until the day is over.
          </li>
          <li>
            A <strong>skipped</strong> dose counts as not taken, like a missed one. Your history lists
            it as Skipped, so you can tell the two apart.
          </li>
          <li>
            After you <strong>change the schedule</strong>, only the days since the change count, so the
            percentage may go away until there is enough new history.
          </li>
          <li>
            An <strong>as-needed</strong> supplement has no fixed target, so it shows "As needed"
            instead of a percentage.
          </li>
          <li>
            A scheduled supplement with no dose due in the last 30 days — say a Monday-only item
            added on a Wednesday — shows no percentage until a dose falls due.
          </li>
        </ul>
        <p>
          Because the number is built from your <HelpLink to="/help/log-doses">logged doses</HelpLink>,
          keeping the log current is what keeps it accurate — so backfill any days you missed. Turning
          on <HelpLink to="/help/supplement-reminders">reminders</HelpLink> can help you remember
          scheduled doses.
        </p>
        <Callout kind="tip">
          <p>
            Open <strong>Intake history</strong> on a supplement to see the day-by-day strip and recent
            doses behind the percentage — and to fill in any gaps.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/supplements" variant="outline">
            Review your stack
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
];
