import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "log-workout",
    category: "exercise",
    title: "Log a workout",
    summary: "Record strength and cardio in one place — add exercises, log your sets, and reuse last time's numbers.",
    keywords: [
      "exercise",
      "workout",
      "log",
      "strength",
      "cardio",
      "set",
      "rep",
      "weight",
      "run",
      "gym",
      "training",
    ],
    appRoute: "/exercise",
    related: ["exercise-goal"],
    Body: () => (
      <>
        <p>
          The <strong>Exercise</strong> page is a day-by-day training diary that handles both
          <strong> strength</strong> (sets, reps, weight) and <strong>cardio</strong> (distance,
          duration) in one place. The fields adapt to whatever exercise you add. Your numbers and
          exercise names are encrypted, like the rest of your health data.
        </p>
        <ActionRow>
          <HelpAction to="/exercise">Log a workout</HelpAction>
        </ActionRow>
        <h2>Logging one</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/exercise">Exercise</HelpLink> page, open
              <strong> Log workout</strong>. Give it a name (e.g. "Push day", "Morning run") and pick a
              type.
            </p>,
            <p>
              <strong>Search</strong> the exercise library and tap a result to add it — anything not in
              the library can be added as free text. Each exercise gets its own card.
            </p>,
            <p>
              Log your <strong>sets</strong>. For lifts that's weight × reps; for cardio it's distance
              and/or duration. Use <strong>Add set</strong> for more, mark each set's type
              (warm-up / working / drop / failure), and tap the check to mark it done.
            </p>,
            <p>
              Save. The workout appears under that day, and feeds your weekly summary and volume trend.
            </p>,
          ]}
        </Steps>
        <Callout kind="tip">
          <p>
            When you add an exercise you've done before, its sets are <strong>pre-filled from last
            time</strong>. Adjust them to match the workout you completed. Warm-up and unfinished sets are excluded
            from your training volume by default.
          </p>
        </Callout>
        <p>
          Tracking for someone else? If your family has more than one person, use the person selector at
          the top to switch whose diary you're logging. Each workout can be <strong>edited</strong> or
          <strong> deleted</strong> from its card.
        </p>
      </>
    ),
  },
  {
    slug: "exercise-goal",
    category: "exercise",
    title: "Weekly goal & training trends",
    summary: "Set a weekly active-minutes / workouts target and watch volume, sessions, and the trend over time.",
    keywords: [
      "goal",
      "weekly",
      "active minutes",
      "150",
      "WHO",
      "volume",
      "trend",
      "progress",
      "1RM",
      "consistency",
    ],
    appRoute: "/exercise",
    related: ["log-workout"],
    Body: () => (
      <>
        <p>
          Your goal is <strong>weekly</strong>, following the WHO guideline of at least
          <strong> 150 active minutes</strong> a week. The "This week" card shows a ring for active
          minutes plus your workouts, working-set count, and total lifting volume.
        </p>
        <ActionRow>
          <HelpAction to="/exercise">Set your goal</HelpAction>
        </ActionRow>
        <h2>What's tracked</h2>
        <ul>
          <li>
            <strong>Active minutes & workouts</strong> this week, against your targets — tap
            <strong> Goal</strong> to adjust them.
          </li>
          <li>
            <strong>Training volume</strong> (sets × reps × weight) per day, charted over a 14 / 30 / 90
            day window so you can see whether you're progressing.
          </li>
          <li>
            A compact <strong>Exercise card</strong> on each person's page shows their recent sessions
            and this week's progress, and links straight back here.
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Everything — volume, estimated one-rep-max, personal bests — is calculated on your device
            from your logged sets, never stored on the server. So the more consistently you log, the more
            useful the trends become.
          </p>
        </Callout>
        <p>
          New here? Start by <HelpLink to="/help/log-workout">logging a workout</HelpLink>; a few
          sessions provide more data for the weekly summary and volume trend.
        </p>
      </>
    ),
  },
];
