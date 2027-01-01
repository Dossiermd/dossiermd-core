import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "calendar",
    category: "reminders-calendar",
    title: "Your calendar",
    summary: "See everyone's appointments, tests and vaccinations in one place, and act on them with a click.",
    keywords: [
      "calendar",
      "appointment",
      "appointments",
      "test",
      "vaccination",
      "schedule",
      "events",
      "agenda",
    ],
    appRoute: "/calendar",
    related: ["create-reminder", "notifications", "event-outcomes"],
    Body: () => (
      <>
        <p>
          Your dashboard calendar is a month grid of <strong>everyone's events</strong> — appointments,
          tests, vaccinations and recurring reminders — across every person you track. Each person gets
          their own colour dot, so you can see at a glance whose day is busy. Days with more than three
          events show a "+N more" link that opens a list for that day.
        </p>
        <h2>Add an event</h2>
        <p>
          Use "Add event" to record an appointment, lab test or vaccination. Give it a date, pick the
          person and type, and optionally add a title, notes or location.
          Your medical data is encrypted with a key unique to your family.
        </p>
        <h2>Open an event</h2>
        <p>
          Click any event to open its details, where you can mark it <strong>done</strong>,{" "}
          <strong>cancelled</strong> or <strong>missed</strong>, reschedule it to a future date, delete
          it, or jump to the person it belongs to.
        </p>
        <Callout kind="tip">
          <p>
            See <HelpLink to="/help/event-outcomes">appointments: attended, missed, rescheduled</HelpLink>{" "}
            for what each outcome does, and how recurring events roll forward.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/calendar">Open your calendar</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "create-reminder",
    category: "reminders-calendar",
    title: "Create a recurring reminder",
    summary: "Set up a repeating nudge to log a measurement, take a supplement or record your sleep.",
    keywords: [
      "reminder",
      "reminders",
      "recurring",
      "repeat",
      "every day",
      "weekly",
      "weekday",
      "nudge",
      "log",
    ],
    appRoute: "/reminders",
    related: ["calendar", "notifications", "event-outcomes"],
    Body: () => (
      <>
        <p>
          A reminder is a repeating event that nudges you to <strong>log something regularly</strong> —
          a blood-pressure reading, a daily supplement, or last night's sleep. The{" "}
          <HelpLink to="/reminders">Reminders</HelpLink> tab collects all of yours in one agenda, with
          your coming appointments.
        </p>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/reminders">Reminders</HelpLink>, press <strong>Add reminder</strong>{" "}
              and choose for whom and what it is for: a medication, a supplement, an appointment, a
              measurement, sleep or something custom. A medication or supplement opens its own
              schedule, where you set its dose times.
            </p>,
            <p>
              Set the <strong>repeat</strong>: every N days, weeks, months or years. For weekly
              reminders you can also pick <strong>specific weekdays</strong> — for example Monday,
              Wednesday and Friday.
            </p>,
            <p>
              Choose an <strong>end condition</strong> if you want one: never, stop on a date, or stop
              after a set number of occurrences.
            </p>,
          ]}
        </Steps>
        <p>
          Once it's running, the reminder appears on your calendar and pops up in the bell when it's
          due. Logging the thing it's about — a reading, a supplement dose — never resolves or advances
          the reminder itself: a reading clears that day's reminder, each dose clears that day's
          earliest one, and the reminder moves on to its next due day by itself, so
          you rarely have to dismiss anything by hand. A custom reminder has nothing to log, so mark
          it done yourself.
        </p>
        <p>
          Turn any reminder on or off with the switch beside it in the list; an appointment stays on
          your calendar when its reminder is off.
        </p>
        <Callout kind="note">
          <p>
            Supplement reminders come from a supplement's own schedule: one per dose time (for
            example 8am and 8pm), on the days it's due, at that clock time in the schedule's time
            zone. See{" "}
            <HelpLink to="/help/notifications">notifications and the bell</HelpLink>.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/reminders">Go to reminders</HelpAction>
          <HelpAction to="/supplements" intent="add-supplement" variant="outline">
            Add a supplement
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "notifications",
    category: "reminders-calendar",
    title: "Notifications and the bell",
    summary: "Reminders show up in the bell when they're due and tidy themselves up after you read them.",
    keywords: [
      "notification",
      "notifications",
      "bell",
      "alert",
      "due",
      "supplement reminder",
      "mark taken",
      "dismiss",
    ],
    appRoute: "/",
    related: ["create-reminder", "calendar", "event-outcomes"],
    Body: () => (
      <>
        <p>
          The bell in the top bar is where due reminders and family-history nudges land. A badge shows
          how many are unread, and new ones arrive live — you don't need to refresh the page.
        </p>
        <h2>What shows up</h2>
        <ul>
          <li>
            <strong>Reminders</strong> — an appointment, test or recurring log that has entered its
            reminder window.
          </li>
          <li>
            <strong>Family-history nudges</strong> — a gentle "consider discussing with your doctor"
            note when a close relative in a connected family logs a hereditary condition.
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Notifications never store your sensitive text. The message you see is composed on your
            device from data you've already unlocked.
          </p>
        </Callout>
        <h2>They clear themselves</h2>
        <p>
          Once you've read a notification, it disappears on its own about <strong>24 hours</strong>{" "}
          later — so the bell self-clears instead of piling up. Anything still unread stays put until
          you look at it.
        </p>
        <h2>Dose reminders</h2>
        <p>
          Tapping a medication or supplement reminder, or a dose that is due on Home, shows{" "}
          <strong>whose dose it is</strong> and the exact regimen. Choose <strong>Taken now</strong>,{" "}
          <strong>Taken earlier, or a different dose</strong> to change the time or amount,{" "}
          <strong>Remind me in an hour</strong>, or <strong>Skip this dose</strong> if you are not
          taking it. Nothing is logged until you choose. A skipped dose stops its reminder and counts
          as not taken. A reminder with a dose time arrives at that time in the schedule's time zone, not at the start of the day.
        </p>
        <ActionRow>
          <HelpAction to="/supplements">Open supplements</HelpAction>
          <HelpLink to="/reminders">View all reminders</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "event-outcomes",
    category: "reminders-calendar",
    title: "Appointments: attended, missed, rescheduled",
    summary: "Record what happened to each appointment, and let recurring events roll forward either way.",
    keywords: [
      "outcome",
      "attended",
      "completed",
      "missed",
      "no-show",
      "cancelled",
      "reschedule",
      "recurring",
    ],
    appRoute: "/calendar",
    related: ["calendar", "create-reminder", "notifications"],
    Body: () => (
      <>
        <p>
          Every appointment, test or vaccination starts as <strong>scheduled</strong>. When it's over,
          tell the app what happened so your history is accurate and follow-ups don't slip.
        </p>
        <h2>Mark the outcome</h2>
        <p>Open the event from your <HelpLink to="/calendar">calendar</HelpLink> and choose:</p>
        <ul>
          <li>
            <strong>Attended</strong> — you went; the event is marked completed.
          </li>
          <li>
            <strong>Cancelled</strong> — it didn't go ahead.
          </li>
          <li>
            <strong>Missed</strong> — it was a no-show.
          </li>
        </ul>
        <p>
          A past event that's still marked scheduled prompts you with "what happened?" so nothing is
          left ambiguous. Resolved events move into your <strong>Past</strong> agenda, each badged with
          its outcome.
        </p>
        <Callout kind="tip">
          <p>
            Recurring events roll the series forward <strong>regardless of outcome</strong> — a missed
            or cancelled occurrence still spawns the next one, so a series never stalls just because you
            skipped one.
          </p>
        </Callout>
        <h2>Reschedule</h2>
        <p>
          Need to move an appointment? <strong>Reschedule</strong> clones it to a future date, keeping
          its title, notes and reminders, so you don't have to type it all again.
          {" "}Reschedule is unavailable for events linked to a document, a treatment course or a medication or supplement schedule.
        </p>
        <p>
          Supplement and measurement reminders are different: logging a dose or reading never resolves
          or advances them. Each one moves on to its next due day by itself. A reading clears that
          day's reminder, and each dose clears that day's earliest one. See{" "}
          <HelpLink to="/help/notifications">notifications and the bell</HelpLink>.
        </p>
        <ActionRow>
          <HelpAction to="/calendar">Open your calendar</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "screening-planner",
    category: "reminders-calendar",
    title: "The screening planner",
    summary: "See which routine screenings apply by age and sex, what's due, and schedule them.",
    keywords: [
      "screening",
      "smear",
      "mammogram",
      "bowel",
      "psa",
      "aaa",
      "dental",
      "eye test",
      "prevention",
      "due",
      "overdue",
    ],
    appRoute: "/screening",
    related: ["create-reminder"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/screening">Screening</HelpLink> page (under <em>Records</em>) lists
          the routine screenings that typically apply to a person by <strong>age and sex</strong> —
          smear tests, mammograms, bowel screening, PSA discussions, AAA, dental and eye checks —
          and whether each is <strong>due, overdue, booked, or up to date</strong> based on your
          own calendar history.
        </p>
        <h2>What counts</h2>
        <p>
          Only an event with the type <strong>Screening</strong> and an answer to{" "}
          <strong>Which screening?</strong> counts. Other appointments never do, whatever their
          title. To record one you have already had, add it to the calendar with its date, choose
          the screening, then mark it as attended.
        </p>
        <h2>Schedule one</h2>
        <p>
          <strong>Schedule</strong> creates a calendar event marked as that screening (with a 30-day reminder)
          that repeats on the screening's usual recall interval — completing it rolls the series
          forward like any recurring event.
        </p>
        <h2>Family history</h2>
        <p>
          If a <strong>first-degree relative</strong> has a related hereditary condition on
          record, the planner adds a gentle note that guidelines often suggest starting earlier —
          a question to raise with your doctor, never a diagnosis. This matching happens{" "}
          <strong>on your device</strong> over your already-decrypted records; there is no
          server-side list of which screenings apply to whom.
        </p>
        <ActionRow>
          <HelpLink to="/screening">Open the screening planner</HelpLink>
        </ActionRow>
      </>
    ),
  },
];
