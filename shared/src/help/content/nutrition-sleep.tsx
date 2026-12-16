import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "food-diary",
    category: "nutrition-sleep",
    title: "Log food and track nutrition",
    summary: "Keep a day-by-day food diary grouped by meal, with a calorie ring and macro bars.",
    keywords: [
      "nutrition",
      "food",
      "diary",
      "calories",
      "macros",
      "protein",
      "carbs",
      "fat",
      "meal",
      "serving",
      "diet",
    ],
    appRoute: "/nutrition",
    related: ["nutrition-goals", "barcode-scan", "estimate-food"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/nutrition">Nutrition</HelpLink> page is a food diary. Pick a day with
          the date arrows, and log what you ate under <strong>Breakfast</strong>,{" "}
          <strong>Lunch</strong>, <strong>Dinner</strong> or <strong>Snacks</strong>. Everything is
          totalled into a per-day <strong>calorie ring</strong> and <strong>macro bars</strong> for
          protein, carbs and fat.
        </p>

        <h2>Add a food</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/nutrition">Nutrition</HelpLink> and choose the day, then press{" "}
              <strong>Add food</strong> on a meal.
            </p>,
            <p>
              On the <strong>Search</strong> tab, type a food (e.g. <code>banana</code> or{" "}
              <code>chicken</code>). Results come from the built-in catalog plus any custom foods
              you've saved.
            </p>,
            <p>
              Pick a result, then set the amount. You can size it by{" "}
              <strong>number of servings</strong> or, when the food has a weight or volume, switch
              the unit to enter it directly (e.g. <code>150 g</code> instead of 1.5 servings).
            </p>,
            <p>
              Check the calorie and macro preview, then press <strong>Add to diary</strong>.
            </p>,
          ]}
        </Steps>

        <h3>Custom foods</h3>
        <p>
          Can't find something? Use the <strong>Custom</strong> tab to enter a name and the
          nutrients per serving — handy for home cooking like "Mum's lasagne." Tick{" "}
          <strong>Save to my foods</strong> and it will show up in search next time.
        </p>

        <Callout kind="note">
          <p>
            Food names and nutrients are <strong>encrypted</strong>. Only the day and meal are kept
            in the clear so a day can be assembled without unlocking your data.
          </p>
        </Callout>

        <ActionRow>
          <HelpAction to="/nutrition">Open the food diary</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "nutrition-goals",
    category: "nutrition-sleep",
    title: "Nutrition goals and macros",
    summary: "Set a daily calorie and macro target per person and watch your 14-day trend.",
    keywords: [
      "goal",
      "target",
      "calories",
      "macros",
      "protein",
      "carbs",
      "fat",
      "trend",
      "units",
      "metric",
      "imperial",
    ],
    appRoute: "/nutrition",
    related: ["food-diary", "barcode-scan"],
    Body: () => (
      <>
        <p>
          A goal turns your diary into a daily target. The calorie ring fills toward it and each
          macro bar shows how close you are.
        </p>

        <h2>Set a goal</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/nutrition">Nutrition</HelpLink> page, pick the person (top
              right) you want a goal for.
            </p>,
            <p>
              Press <strong>Goal</strong> and enter a daily calorie target plus protein, carbs and
              fat in grams, then save.
            </p>,
            <p>Log food as usual — the ring and bars now measure each day against that goal.</p>,
          ]}
        </Steps>
        <p>
          Each person has their <strong>own</strong> goal, so a household member's targets never
          mix with yours.
        </p>

        <h3>The 14-day calorie trend</h3>
        <p>
          Below the day view, a trend chart sums a chosen nutrient per day across the recent window
          (up to <strong>14 days</strong>), so you can see whether you're trending toward your
          target rather than judging a single day. Switch the metric between calories, protein,
          carbs and fat.
        </p>

        <Callout kind="tip">
          <p>
            <strong>Food units</strong> (metric or imperial) come from your Settings or onboarding
            and only change how serving sizes are shown and entered (g vs oz, ml vs fl oz). They are
            separate from your <strong>body units</strong> for height and weight. Calories always
            stay kcal and macros stay grams in both systems. Change them in{" "}
            <HelpLink to="/settings">Settings</HelpLink>.
          </p>
        </Callout>

        <ActionRow>
          <HelpAction to="/nutrition">Open nutrition</HelpAction>
          <HelpAction to="/settings" variant="outline">
            Food and nutrition units
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "estimate-food",
    category: "nutrition-sleep",
    title: "Estimate a meal from a photo or a description",
    summary:
      "Describe what you ate, or photograph the plate, and get a proposed set of entries to check before saving.",
    keywords: [
      "estimate",
      "photo",
      "picture",
      "camera",
      "describe",
      "approx",
      "approximate",
      "ai",
      "guess",
      "meal photo",
    ],
    appRoute: "/nutrition",
    related: ["food-diary", "barcode-scan", "nutrition-goals"],
    Body: () => (
      <>
        <p>
          You can <strong>describe a meal in a sentence</strong> to get proposed food entries to
          review and save. Photo estimates are also available when your server has a vision model
          configured.
        </p>

        <h2>Describe what you ate</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/nutrition">Nutrition</HelpLink>, press <strong>Add food</strong>{" "}
              on a meal, and choose the <strong>Estimate</strong> tab.
            </p>,
            <p>
              Type it the way you'd say it — <em>“two eggs, wholemeal toast and a black coffee”</em>
              . Amounts help (“200g chicken”, “8 oz of chicken”, “half an avocado”), but aren't
              required.
            </p>,
            <p>
              Press <strong>Estimate</strong>. Each food we recognised comes back as its own line,
              with the numbers from our food database. Anything we couldn't match is shown as we
              heard it so you can fix or skip it.
            </p>,
            <p>
              Check the lines, remove anything wrong, and save. <strong>Nothing is written until
              you confirm</strong>.
            </p>,
          ]}
        </Steps>

        <Callout kind="note">
          Description estimates use a text parser to match your words against the server's food
          catalog. They require a connection to DossierMD, but no external AI service.
        </Callout>

        <h2>Photograph the plate</h2>
        <p>
          If your server has been set up with a vision model, a <strong>Use a photo</strong> button
          appears next to the description box. Take the picture, and the same review step follows:
          proposed lines, yours to correct, saved only when you confirm.
        </p>
        <p>
          If you don't see that button, this server has no vision model configured — the
          description box still works.
        </p>

        <h2>Where your photo goes</h2>
        <p>
          Before it is stored, every photo is stripped of its hidden metadata — including the{" "}
          <strong>GPS coordinates</strong> phones attach — shrunk, and re-saved. It is then
          encrypted with your family's key. Authorised viewing, photo estimation and your own
          portable archive can read the photo.
        </p>
        <Callout kind="note">
          If your server is set up to use an <strong>outside</strong> AI provider for photos, we
          ask you first, name the provider, and only send the picture itself — never your name,
          your age, your other entries or anything else from your record. You can withdraw that
          at any time, and photo estimates simply stop.
        </Callout>

        <h2>Why some entries say “Approx”</h2>
        <p>
          An estimated entry is marked <strong>Approx</strong> in your diary, and each day says
          roughly how much of its calories were estimated rather than measured or looked up. A
          barcode scan uses catalog data for a product; an estimate can also be uncertain about
          the food and portion size. These labels preserve that distinction in your diary and in
          reports that include estimated rows.
        </p>
        <ActionRow>
          <HelpAction to="/nutrition">Open Nutrition</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "barcode-scan",
    category: "nutrition-sleep",
    title: "Scan a barcode",
    summary: "Look up packaged food in your server's catalog by scanning or entering its barcode.",
    keywords: [
      "barcode",
      "scan",
      "camera",
      "upc",
      "ean",
      "packaged food",
      "lookup",
      "android",
      "ml kit",
    ],
    appRoute: "/nutrition",
    related: ["food-diary", "nutrition-goals", "estimate-food"],
    Body: () => (
      <>
        <p>
          Scanning a packaged food's barcode prefills its name and nutrients so you can log it in a
          tap. Open <strong>Add food</strong> on the <HelpLink to="/nutrition">Nutrition</HelpLink>{" "}
          page and use the <strong>Barcode</strong> box at the top of the Search tab.
        </p>

        <h2>How it works on each device</h2>
        <ul>
          <li>
            <strong>Android app:</strong> tap to scan with the camera — barcodes are read on-device
            with ML Kit and the food is looked up automatically.
          </li>
          <li>
            <strong>iOS app:</strong> tap to scan with the camera, then review the food found in the
            catalog.
          </li>
          <li>
            <strong>Web:</strong> type or paste the barcode number and press{" "}
            <strong>Look up</strong>. On browsers that support it, a <strong>Scan</strong> button
            opens your camera and reads the code for you (using the browser's BarcodeDetector, with
            a fallback decoder otherwise).
          </li>
        </ul>

        <Callout kind="note">
          <p>
            Lookups read the <strong>local food database</strong> on your own server — there is{" "}
            <strong>no per-lookup call</strong> to an outside food-data provider.
          </p>
        </Callout>

        <p>
          If a code isn't found, the catalog may not be loaded with that product yet. You can search
          by name instead, or add it once on the <strong>Custom</strong> tab. To stock the database
          with millions of products, see{" "}
          <HelpLink to="/help/food-databases">Food databases</HelpLink>.
        </p>

        <ActionRow>
          <HelpAction to="/nutrition">Open the food diary</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "sleep-tracking",
    category: "nutrition-sleep",
    title: "Track your sleep",
    summary: "Log one entry per night and watch duration, quality and awakenings trend over time.",
    keywords: [
      "sleep",
      "night",
      "bedtime",
      "wake",
      "duration",
      "quality",
      "awakenings",
      "latency",
      "nocturia",
      "insomnia",
      "reminder",
      "shift work",
    ],
    appRoute: "/sleep",
    related: ["food-diary", "nutrition-goals"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/sleep">Sleep</HelpLink> page keeps a nightly journal. You log{" "}
          <strong>one entry per night</strong> — dated by the morning you woke up — and the page
          turns it into trends.
        </p>

        <h2>Log a night</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/sleep">Sleep</HelpLink> and press <strong>Log sleep</strong>.
            </p>,
            <p>
              Set the <strong>night of</strong> date (the morning you woke), then your bedtime and
              wake time — the duration is worked out for you and shown as you type. A bedtime later
              than your wake time is taken as the previous evening. If you don't remember the clock
              times, switch to <strong>Just how long</strong> and enter the total instead.
            </p>,
            <p>
              Rate <strong>quality</strong> from 1 to 5, and note how many <strong>times you woke</strong>{" "}
              and how many <strong>times you got up to urinate</strong> (nocturia). Add a short note if
              you like, then save.
            </p>,
            <p>
              Logged the wrong time? Open the night in the nightly journal and press{" "}
              <strong>edit</strong> — you don't need to delete it and start again. Each person keeps
              one entry per night, so logging the same night twice offers to edit the first one.
            </p>,
          ]}
        </Steps>

        <h3>Your sleep analytics</h3>
        <p>
          Choose a window of <strong>7</strong>, <strong>30</strong> or <strong>90</strong> nights
          to see summary tiles — average duration, quality, time to fall asleep (latency),
          awakenings and nights logged — plus a trend chart you can switch between metrics, and an
          average bedtime, wake time and consistency rating.
        </p>

        <h3>A nightly reminder</h3>
        <p>
          In <strong>Remind me to log sleep</strong>, pick a time and either{" "}
          <strong>Every day</strong> or <strong>Specific days</strong>. The weekday chips suit shift
          work — pick only the days you want a nudge. The reminder shows up in your{" "}
          <HelpLink to="/reminders">reminders</HelpLink> and notifications, and tapping it opens the
          sleep logger. Use <strong>Clear reminder</strong> to stop it.
        </p>

        <Callout kind="note">
          <p>
            Times, ratings and your journal are <strong>encrypted</strong>. If you track sleep for
            another person, switch to them with the person picker at the top.
          </p>
        </Callout>

        <ActionRow>
          <HelpAction to="/sleep">Open sleep tracking</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "cycle-tracking",
    category: "nutrition-sleep",
    title: "Track your menstrual cycle",
    summary:
      "Log periods, symptoms and mood, and get next-period and fertile-window predictions from your own history.",
    keywords: [
      "cycle",
      "menstrual",
      "period",
      "flow",
      "ovulation",
      "fertile",
      "fertility",
      "pms",
      "symptoms",
      "mood",
      "cramps",
      "luteal",
      "follicular",
      "reminder",
      "intimacy",
    ],
    appRoute: "/cycle",
    related: ["sleep-tracking", "food-diary"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/cycle">Cycle</HelpLink> page tracks periods and how you feel across the
          month. You log a day's flow, symptoms and mood, and it works out your cycle day, current
          phase, and a prediction of your next period and fertile window from your own history.
        </p>

        <h2>Where intimacy logs go</h2>
        <p>
          <strong>Log intimacy</strong> saves to your own day's entry. After saving, choose{" "}
          <strong>View</strong> to open the <HelpLink to="/intimacy">Intimacy</HelpLink> page, or
          reopen Log intimacy and choose <strong>View intimacy history</strong>. No period
          tracking is needed, and you can keep Cycle hidden. Intimacy stays out of reports and
          assistant answers; your own backups and portable archive keep it.
        </p>

        <h2>Log a day</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/cycle">Cycle</HelpLink>. The editor defaults to today — pick any
              date to log or edit it.
            </p>,
            <p>
              Set the <strong>flow</strong> (spotting, light, medium, heavy, or none), tap any{" "}
              <strong>symptoms</strong> (cramps, headache, bloating…) and a <strong>mood</strong>,
              add a note, and save. Re-saving a day updates it.
            </p>,
            <p>
              Optionally, under <strong>Fertility &amp; temperature</strong>, record your{" "}
              <strong>basal body temperature</strong>, an <strong>ovulation (LH) test</strong>{" "}
              result, <strong>cervical mucus</strong> and whether you had <strong>sex</strong> —
              useful when trying to conceive or confirming ovulation.
            </p>,
          ]}
        </Steps>

        <h3>Predictions &amp; insights</h3>
        <p>
          Once you've logged a couple of periods, the status bar shows your{" "}
          <strong>cycle day</strong>, <strong>phase</strong>, a{" "}
          <strong>next-period window</strong> (a range, wider when your cycles vary), and your{" "}
          <strong>fertile window</strong>. The calendar marks period, predicted-period, fertile and
          ovulation days, and the insights card shows your average cycle and period length and how
          regular your cycles are — with a note when cycles are irregular. If you log temperature, a{" "}
          <strong>BBT chart</strong> shows the post-ovulation rise, and{" "}
          <strong>Symptom patterns by phase</strong> surfaces tendencies like "headaches mostly in
          your luteal phase". Predictions improve as you log more.
        </p>

        <h3>A daily reminder</h3>
        <p>
          In <strong>Daily reminder</strong>, pick a time and we'll nudge you to log each day; the
          reminder shows in your <HelpLink to="/reminders">reminders</HelpLink> and clears itself
          once you've logged that day. Tapping it opens the cycle logger.
        </p>

        <Callout kind="note">
          <p>
            Your flow, symptoms, mood and notes are <strong>encrypted</strong>, and all predictions
            are computed on your device — the server never reads them. Predictions are estimates from
            your history, not contraception guidance or medical advice; cycles vary, so check with a
            clinician with any concerns.
          </p>
        </Callout>

        <ActionRow>
          <HelpAction to="/cycle">Open cycle tracking</HelpAction>
        </ActionRow>
      </>
    ),
  },
];
