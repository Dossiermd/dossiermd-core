import { Callout, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "care-team",
    category: "care-admin",
    title: "Keep a care team directory",
    summary: "Doctors, clinics and pharmacies — specialties, phone numbers and notes in one place.",
    keywords: ["doctor", "gp", "clinic", "pharmacy", "specialist", "care team", "provider", "contact"],
    appRoute: "/care-team",
    related: ["insurance-wallet", "physician-report"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/care-team">Care team</HelpLink> page lists everyone who looks after
          your family. Add your GP and pharmacy once for the whole family, and tie a specialist to
          the person they treat.
        </p>
        <Steps>
          {[
            <p>Open <strong>Care team</strong> and choose <strong>Add provider</strong>.</p>,
            <p>Give the provider a name, and optionally a specialty, phone, email and address.</p>,
            <p>
              Pick <strong>Whole family</strong> or a specific person under "Mainly for".
            </p>,
          ]}
        </Steps>
        <p>
          Providers group by specialty, phone numbers are tap-to-call, and the directory is
          searchable from the global search.
        </p>
        <Callout kind="note">
          <p>
            A provider's specialty can reveal a diagnosis, so everything about a provider — name,
            specialty, contact details — is encrypted at rest. The server decrypts these details
            through an audited process when you view them.
          </p>
        </Callout>
      </>
    ),
  },
  // Three-way twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift (pinned by
  // web/src/pages/helpDeletionCopy.test.tsx).
  {
    slug: "insurance-wallet",
    category: "care-admin",
    title: "Track insurance policies & renewals",
    summary: "Policy and member numbers at hand, with a renewal countdown and a yearly reminder.",
    keywords: ["insurance", "policy", "member number", "renewal", "cover", "claim"],
    appRoute: "/insurance",
    related: ["care-team", "create-reminder"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/insurance">Insurance</HelpLink> page stores
          the insurer, policy and member numbers, coverage notes, and who it covers. Set the
          renewal date to get a countdown badge — and press the bell icon on a policy to add a
          <strong> yearly renewal reminder</strong> to the calendar.
        </p>
        <Callout kind="note">
          <p>
            Policy and member numbers are encrypted; only the renewal date is visible to the
            server, so it can drive the countdown without learning who insures you. Insurance
            details are never fed to the AI assistant.
          </p>
        </Callout>
        <p>
          Forwarded a bill, receipt or an explanation of benefits to your Inbox? Add it as an
          expense or a claim when you file it, and the file stays attached.
        </p>
      </>
    ),
  },
  {
    slug: "newborn-log",
    category: "care-admin",
    title: "Log newborn care — feeds, pumping, nappies",
    summary: "One-tap logging with a running nursing timer, daily totals, and the gap since the last feed.",
    keywords: ["newborn", "baby", "nursing", "breastfeeding", "bottle", "pump", "diaper", "nappy", "feed"],
    appRoute: "/newborn",
    Body: () => (
      <>
        <p>
          The <HelpLink to="/newborn">Newborn</HelpLink> page (under Reproductive health) is built
          for quick logging of feeds, pumping and nappies. Select the baby with the person switcher first.
        </p>
        <ul>
          <li>
            <strong>Nurse · left / right</strong> starts a running timer — tap{" "}
            <strong>Finish</strong> when done and the duration is kept.
          </li>
          <li>
            <strong>Bottle / pump</strong> asks only for the volume.
          </li>
          <li>
            <strong>Nappy</strong> logs wet, dirty or both in one tap.
          </li>
        </ul>
        <p>
          The tiles above the history show the gap since the last feed and today's totals; each
          day's entries group together so you can answer "how many feeds yesterday?" at a glance.
        </p>
      </>
    ),
  },
  {
    slug: "treatment-cycles",
    category: "care-admin",
    title: "Track a treatment cycle (chemo / biologics)",
    summary: "Cycle-based regimens with an at-a-glance current cycle/day and infusion-day reminders.",
    keywords: ["treatment", "chemo", "chemotherapy", "biologic", "infusion", "cycle", "folfox", "regimen", "injection"],
    appRoute: "/treatments",
    related: ["episodes", "create-reminder"],
    Body: () => (
      <>
        <p>
          <HelpLink to="/treatments">Treatment cycles</HelpLink> tracks cycle-based therapy —
          chemo, biologics, infusions. Enter the regimen, its start date, the cycle length, and
          how many cycles are planned; the page then shows the current cycle and day at a glance
          ("C3D8" — cycle 3, day 8 of a 14-day cycle), and marks the course complete when it's
          done.
        </p>
        <p>
          Press the bell on an active regimen to add <strong>infusion-day reminders</strong> to
          the calendar — one on day 1 of each cycle, capped at the number of cycles planned. Log
          side-effects as <HelpLink to="/episodes">Episodes</HelpLink> and injection sites as
          doses.
        </p>
        <Callout kind="note">
          <p>
            A regimen name can reveal sensitive health information, so it is encrypted and kept
            out of stored reminder and notification text.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "data-quality",
    category: "care-admin",
    title: "Review gaps in your records",
    summary: "Check recent entries, document-processing problems and missing profile information.",
    keywords: ["data quality", "completeness", "stale", "missing", "console", "freshness"],
    appRoute: "/data-quality",
    related: ["year-in-review"],
    Body: () => (
      <>
        <p>
          <HelpLink to="/data-quality">Data quality</HelpLink> shows gaps in your records:
          the most recent entry per person per domain, documents stuck or failed in parsing,
          overdue calendar events, and people missing a sex or birth year (which screening and
          growth features rely on). It also lists dates of birth or passing that can't be right,
          and anyone recorded as their own ancestor.
        </p>
        <Callout kind="note">
          <p>
            This console is built entirely from unencrypted scheduling metadata — opening it never
            decrypts any health data.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "year-in-review",
    category: "care-admin",
    title: "See your year in review",
    summary: "An annual summary — workouts, episodes, appointments, adherence — composed on your device.",
    keywords: ["year", "review", "annual", "summary", "report", "highlights"],
    appRoute: "/year-review",
    related: ["data-quality", "physician-report"],
    Body: () => (
      <>
        <p>
          <HelpLink to="/year-review">Year in review</HelpLink> summarises the last 12 months for
          one person: workouts and total training time, episodes and their trend, appointments
          attended, sleep nights logged, questionnaires taken, and current medication adherence.
          Use <strong>Print</strong> to hand a copy to a clinician.
        </p>
        <p>
          Everything is computed on your device from your decrypted records at the moment you open
          the page — nothing is precomputed or stored.
        </p>
      </>
    ),
  },
];
