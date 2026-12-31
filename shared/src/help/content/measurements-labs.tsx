import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "track-measurements",
    category: "measurements-labs",
    title: "Track a measurement over time",
    summary: "Log vitals like weight, blood pressure or glucose on a person and watch them trend.",
    keywords: [
      "measurement",
      "vitals",
      "weight",
      "blood pressure",
      "glucose",
      "height",
      "bmi",
      "time series",
      "reading",
    ],
    appRoute: "/people",
    related: ["measurements-page-ranges", "measurement-charts", "custom-metrics", "lab-results"],
    Body: () => (
      <>
        <p>
          Measurements are your own readings over time — weight, height, blood pressure, blood
          glucose, temperature and more. Each one belongs to a person, so you can keep a separate
          history for everyone in your <HelpLink to="/people">family</HelpLink>. The dedicated{" "}
          <HelpLink to="/measurements">Measurements</HelpLink> page brings them all together — see{" "}
          <HelpLink to="/help/measurements-page-ranges">the Measurements page &amp; reference ranges</HelpLink>.
        </p>
        <h2>Log a reading</h2>
        <Steps>
          {[
            <p>
              Open a person from <HelpLink to="/people">People</HelpLink> and find the
              <strong> Measurements</strong> card.
            </p>,
            <p>
              Click <strong>Log measurement</strong> and pick what you measured. The tiles show the
              ones you logged last, and <strong>All</strong> searches the full list. Enter the value and its unit, and choose the date. For blood pressure you
              enter both the systolic and diastolic numbers.
            </p>,
            <p>Save. The new reading is added to that metric's series and the chart updates.</p>,
          ]}
        </Steps>
        <Callout kind="note">
          <p>
            Only the date, metric type and unit are stored in the clear so a series can be ordered
            and filtered. The actual values are <strong>encrypted</strong> with your family's key —
            see <HelpLink to="/help/how-encryption-works">how encryption works</HelpLink>.
          </p>
        </Callout>
        <h2>Reading the card</h2>
        <p>
          The metric dropdown opens to whichever metric has the <strong>most recent</strong>{" "}
          reading, with the latest value shown beside it. Switch metrics to chart a different
          series. If you have both a recent weight and height, the card also shows an{" "}
          <strong>estimated BMI</strong>. Expand <strong>Recent readings</strong> to see or delete
          individual entries.
        </p>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">
            Add a person
          </HelpAction>
          <HelpLink to="/people">Go to People</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "measurement-charts",
    category: "measurements-labs",
    title: "Reading charts and trends",
    summary: "How the trend chart works, including hover details and paired blood-pressure lines.",
    keywords: ["chart", "trend", "graph", "hover", "tooltip", "systolic", "diastolic", "plot"],
    appRoute: "/people",
    related: ["measurements-page-ranges", "track-measurements", "lab-results", "custom-metrics"],
    Body: () => (
      <>
        <p>
          Every metric with data draws a simple line chart on the person's{" "}
          <strong>Measurements</strong> card, plotting each reading by date so you can see the
          direction of travel at a glance.
        </p>
        <h2>Hover for details</h2>
        <p>
          Move your pointer across the chart — on a phone, touch and drag along it — and the nearest
          point lights up with its exact <strong>value and date</strong>. This makes it easy to read
          off a specific entry without expanding the list below.
        </p>
        <h2>Blood pressure</h2>
        <p>
          Blood pressure is a paired reading, so its chart draws <strong>two lines at once</strong>{" "}
          — systolic and diastolic — over the same dates. Both points are shown together when you
          hover, so you can see how the pair moves over time.
        </p>
        <Callout kind="tip">
          <p>
            The value axis scales to your readings, so even small changes are visible. In
            Measurements, when fewer than 5 readings are in view, the chart spans the whole window
            you picked instead of stretching them to fill it, so a single reading shows where it sits
            in time. Use the metric dropdown above the chart to switch which series is plotted.
          </p>
        </Callout>
        <p>
          Lab analytes reuse the same chart to trend a single test across panels — see{" "}
          <HelpLink to="/help/lab-results">record lab and test results</HelpLink>.
        </p>
        <ActionRow>
          <HelpLink to="/people">Open a person</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "lab-results",
    category: "measurements-labs",
    title: "Record lab and test results",
    summary: "Enter lab panels with reference ranges and abnormal flags, and trend an analyte over time.",
    keywords: [
      "lab",
      "labs",
      "test results",
      "panel",
      "analyte",
      "reference range",
      "abnormal",
      "flag",
      "hba1c",
      "lipid",
      "blood count",
      "loinc",
    ],
    appRoute: "/labs",
    related: ["track-measurements", "measurement-charts", "custom-metrics"],
    Body: () => (
      <>
        <p>
          Lab results are the <strong>clinician-reported</strong> side of your data — values from a
          lab or doctor — as distinct from the vitals you track yourself. They arrive in{" "}
          <strong>panels</strong>: a test event on a date, like a one-off HbA1c, a lipid panel or a
          full blood count. The <HelpLink to="/labs">Lab results</HelpLink> page (under{" "}
          <em>Records</em>) lists everyone's panels — filter by person or panel type, or show only
          panels with abnormal flags.
        </p>
        <h2>Panels and analytes</h2>
        <p>
          A panel groups one or more <strong>analytes</strong> (the individual things measured).
          Each analyte carries its value and unit, a <strong>reference range</strong>, and a{" "}
          <strong>flag</strong>: low or high when the value falls outside that result's own range,
          or the flag printed on the report, such as critical, when you record it.
        </p>
        <h2>Add a panel</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/labs">Lab results</HelpLink> page pick a person and click{" "}
              <strong>Add results</strong> (or use the <strong>Test results</strong> card on a
              person's page).
            </p>,
            <p>
              Pick a panel template. The built-in catalog <strong>pre-fills</strong> the usual
              analytes with their canonical units and suggested adult reference ranges. Change each
              range to match the report; a range you leave unchanged is labelled suggested.
            </p>,
            <p>
              Set the collection date and fill in each value (the flag previews live). If the report
              marks a result, for example as critical, choose that under{" "}
              <strong>Flag on the report</strong>. Optionally link the panel to its source{" "}
              <HelpLink to="/documents">document</HelpLink>.
            </p>,
          ]}
        </Steps>
        <h2>Trend one analyte</h2>
        <p>
          With a person selected, pick a single analyte and chart it <strong>across panels</strong>,
          so you can watch one value — say HbA1c — move across many test dates. Panel names, notes
          and each result's details are encrypted; only the analyte name, date and source stay in
          the clear so trends can be assembled.
        </p>
        <Callout kind="tip">
          <p>
            Use lab panels for results <em>handed to you by a lab</em>; use{" "}
            <HelpLink to="/help/track-measurements">measurements</HelpLink> for readings you take at
            home.
          </p>
        </Callout>
        <ActionRow>
          <HelpLink to="/labs">Open lab results</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "custom-metrics",
    category: "measurements-labs",
    title: "Custom metrics and glucose analytics",
    summary: "Track anything by name with a custom metric, and read Libre-style glucose analytics.",
    keywords: [
      "custom metric",
      "other",
      "glucose",
      "cgm",
      "libre",
      "time in range",
      "gmi",
      "a1c",
      "units",
      "mmol",
    ],
    appRoute: "/people",
    related: ["track-measurements", "measurement-charts"],
    Body: () => (
      <>
        <p>
          If the metric you want isn't in the standard list, you can track{" "}
          <strong>anything by name</strong>.
        </p>
        <h2>Log a custom metric</h2>
        <Steps>
          {[
            <p>
              On the <strong>Measurements</strong> card, click <strong>Log measurement</strong> and
              choose <strong>All</strong>.
            </p>,
            <p>
              Type a <strong>name</strong> (for example "Ketones") and choose{" "}
              <strong>Add “Ketones” as your own measurement</strong>. Then enter a unit and the value.
            </p>,
            <p>
              Next time, pick it from the list and the readings group into{" "}
              <strong>one series</strong> with its own chart, just like a built-in metric.
            </p>,
          ]}
        </Steps>
        <Callout kind="tip">
          <p>
            Keep the name and unit consistent across readings so they trend together rather than
            splitting into separate series.
          </p>
        </Callout>
        <h2>Glucose analytics</h2>
        <p>
          When a person has blood-glucose readings, an extra{" "}
          <strong>Glucose analytics</strong> card appears on their page. It computes Libre-style
          figures over a window you choose (7, 14, 30 or 90 days): a{" "}
          <strong>Time in Ranges</strong> breakdown, average glucose, GMI (an estimated A1c) and
          glucose variability. It works whether you log readings by hand or import them in bulk from
          a CGM — see <HelpLink to="/help/import-measurements">importing measurements</HelpLink>.
        </p>
        <Callout kind="note">
          <p>
            Because readings are stored as discrete values rather than a continuous trace, the
            percentages approximate true time-in-range and are labelled accordingly.
          </p>
        </Callout>
        <ActionRow>
          <HelpLink to="/people">Open a person</HelpLink>
          <HelpLink to="/integrations">Connect a data source</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "measurements-page-ranges",
    category: "measurements-labs",
    title: "The Measurements page & reference ranges",
    summary:
      "Chart any metric in one place, and set your own reference ranges (glucose, BMI, heart rate…), with a general suggestion to start from.",
    keywords: [
      "measurements page",
      "reference range",
      "normal range",
      "target",
      "glucose range",
      "bmi range",
      "heart rate range",
      "band",
      "threshold",
      "edit range",
      "default range",
    ],
    appRoute: "/measurements",
    related: ["track-measurements", "measurement-charts", "custom-metrics", "lab-results"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/measurements">Measurements</HelpLink> page is the one place to review a
          person's vitals: pick a <strong>person</strong> and a <strong>metric</strong>, chart the
          series with the <strong>7D / 14D / 30D / 90D / 1Y / All / Custom</strong> selector, and
          see recent readings — all without hopping between profile cards. The Measurements card on a
          person's page is a compact summary that links here with <strong>Open</strong>.
        </p>
        <h2>Choosing a window</h2>
        <p>
          When you open a metric, the window widens if needed to the narrowest one that holds its{" "}
          <strong>latest reading</strong>, so an older reading is never hidden behind an empty chart.
          Once you pick a window yourself, switching metrics keeps it. If your latest reading is
          older than the window you pick, the chart says when it was and offers a button that widens
          the window to include it.
        </p>
        <p>
          For most metrics the analytics show only what the readings can support: one reading gets
          no statistics, 2–4 readings get the key figures (such as latest, average and range), and
          the median, spread and patterns appear once the window holds <strong>5 readings</strong>{" "}
          — or 5 days, for daily totals such as steps.
        </p>
        <h2>Your range</h2>
        <p>
          A chart shades a <strong>reference band</strong>, and a reading is described as{" "}
          <strong>Within your range</strong>, <strong>Above your range</strong> or{" "}
          <strong>Below your range</strong>, only once <em>you</em> have chosen a range for that
          metric. The range is yours: until you choose one, a metric shows no band and no
          “Within / Above / Below your range” verdict.
        </p>
        <p>
          A few safety and screening checks do not wait for your range. For example, blood-pressure
          staging, the glucose time-in-range targets and the “very high” or “very low” reading
          alerts still apply a fixed general limit. They are not a diagnosis.
        </p>
        <p>
          For many metrics the app <strong>suggests</strong> a general reference — for example a
          general adult reference, or one based on a condition in the person’s record. A suggestion
          is general information, not medical advice, and it only applies when you accept it or
          edit it. If your clinician gave you a range, use that one.
        </p>
        <h2>Choose a range</h2>
        <p>
          Ranges are set <strong>per person</strong>. A clinician may give you a tighter glucose
          target, or a different band for your age.
        </p>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/measurements">Measurements</HelpLink>, choose the person and the
              metric, then click <strong>Choose a range</strong> when the app has a suggestion to offer,
              or <strong>Edit range</strong> to type your own (for metrics with no suggestion, such
              as weight or a custom metric, <strong>Edit range</strong> is the way in).
            </p>,
            <p>
              The fields open on the suggested range when there is one. Change the{" "}
              <strong>Low</strong> and <strong>High</strong> (and optionally a{" "}
              <strong>Target</strong> line), then save — or press{" "}
              <strong>Use suggested range</strong> to accept the suggestion as it is. That button saves
              straight away and ignores any edits you have not saved in the form. A blank field
              means <strong>no limit on that side</strong>. If you already have a range, a side you
              left blank stays blank when you reopen the form.
            </p>,
            <p>
              The chart then shades <em>your</em> band and labels it “your range”. To stop comparing
              readings with a range, open <strong>Edit range</strong>, press{" "}
              <strong>Remove my range</strong> and confirm.
            </p>,
          ]}
        </Steps>
        <Callout kind="note">
          <p>
            Suggested ranges are general information, not medical advice or a diagnosis. Ranges are
            set per person. They're stored as
            plain thresholds (not personal health data), so they aren't encrypted the way your
            readings are — and they ride along in your{" "}
            <HelpLink to="/help/portable-archive">portable archive</HelpLink>.
          </p>
        </Callout>
        <ActionRow>
          <HelpLink to="/measurements">Open Measurements</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "episodes",
    category: "measurements-labs",
    title: "Log episodes, flares and bouts of illness",
    summary: "Track bounded events — a migraine attack, an asthma flare, a dose of flu — with duration and severity.",
    keywords: [
      "episode",
      "flare",
      "attack",
      "migraine",
      "seizure",
      "hypo",
      "asthma",
      "severity",
      "diary",
      "flu",
      "cold",
      "illness",
      "infection",
      "stomach bug",
    ],
    appRoute: "/episodes",
    related: ["track-measurements", "measurement-charts"],
    Body: () => (
      <>
        <p>
          Measurements are points and records are diagnoses; an <strong>episode</strong> is a
          bounded event — "started 14:00, lasted 3 hours, severity 7, resolved". Use the{" "}
          <HelpLink to="/episodes">Episodes</HelpLink> page (under <em>Track</em>) for migraine
          attacks, asthma flares, IBD flares, seizures, hypos and panic attacks — and equally for
          one-off bouts of ordinary illness: a week of flu, a stomach bug, a UTI. Or any kind you
          type yourself.
        </p>
        <h2>Log an episode</h2>
        <Steps>
          {[
            <p>
              On <HelpLink to="/episodes">Episodes</HelpLink>, click <strong>Log episode</strong>{" "}
              and pick (or type) the kind.
            </p>,
            <p>
              Set when it started and how long it lasted — or tick <strong>Still ongoing</strong>{" "}
              and end it later with one tap.
            </p>,
            <p>Optionally rate the severity 0–10 and add a note (what happened, what helped).</p>,
          ]}
        </Steps>
        <h2>What you get back</h2>
        <p>
          A severity-over-time chart and a monthly frequency view per kind — the numbers a
          clinician asks for ("how many attacks a month?"). Episodes also appear on your{" "}
          <HelpLink to="/history">Medical history</HelpLink> timeline, so a week of flu sits in
          the dated record alongside visits and tests. Everything about an episode —
          including <em>what kind</em> it was — is encrypted; only the timing is stored in the
          clear so lists stay fast.
        </p>
        <ActionRow>
          <HelpLink to="/episodes">Open episodes</HelpLink>
        </ActionRow>
      </>
    ),
  },
];
