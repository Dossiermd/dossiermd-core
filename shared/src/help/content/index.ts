import { articles as backupExport } from "./backup-export";
import { articles as careAdmin } from "./care-admin";
import { articles as exercise } from "./exercise";
import { articles as gettingStarted } from "./getting-started";
import { articles as integrations } from "./integrations";
import { HubCopy } from "../../hubCopy";
import { articles as hubs } from "./hubs";
import { articles as measurementsLabs } from "./measurements-labs";
import { articles as nutritionSleep } from "./nutrition-sleep";
import { articles as peopleTree } from "./people-tree";
import { articles as privacySecurity } from "./privacy-security";
import { articles as recordsDocuments } from "./records-documents";
import { articles as remindersCalendar } from "./reminders-calendar";
import { articles as settingsAccount } from "./settings-account";
import { articles as sharing } from "./sharing";
import { articles as supplements } from "./supplements";
import type { HelpArticle, HelpCategory } from "../types";

/**
 * Help-center categories, in sidebar order. Each maps to a `content/<slug>.tsx`
 * module whose articles are aggregated into ARTICLES below. Adding a category = add it
 * here + a content file + an import below.
 */
export const CATEGORIES: HelpCategory[] = [
  { slug: "getting-started", title: "Getting started", description: "Create your account, save your recovery phrase, and learn the basics." },
  { slug: "people-tree", title: "People & family tree", description: "Add people, relationships, and build your health tree." },
  { slug: "records-documents", title: "Records & documents", description: "Conditions, medications, allergies, and uploaded files." },
  { slug: "measurements-labs", title: "Measurements & labs", description: "Track vitals over time and record lab/test results." },
  { slug: "hubs", title: "Condition hubs", description: HubCopy.helpCategory },
  { slug: "supplements", title: "Supplements", description: "Record your supplements, log doses, and review adherence." },
  { slug: "nutrition-sleep", title: "Nutrition, sleep & cycle", description: "Food diary, goals, sleep and menstrual-cycle tracking." },
  { slug: "exercise", title: "Exercise", description: "Log strength & cardio workouts, set weekly goals, and track training." },
  { slug: "reminders-calendar", title: "Reminders & calendar", description: "Appointments, recurring reminders, and notifications." },
  { slug: "care-admin", title: "Care team & admin", description: "Providers, insurance, newborn logging, and data-quality tools." },
  { slug: "sharing", title: "Sharing & connections", description: "Connect families and share documents or reports with a physician." },
  { slug: "privacy-security", title: "Privacy & security", description: "Encryption, where your data lives, your recovery phrase, and the audit log." },
  { slug: "backup-export", title: "Backup & export", description: "Portable archives, exports, and restoring your data." },
  { slug: "integrations", title: "Integrations", description: "Import health data and what's supported where." },
  { slug: "settings-account", title: "Settings & account", description: "Units, coding, members, and closing your account." },
];

/** All help articles, aggregated from the per-category content modules. */
export const ARTICLES: HelpArticle[] = [
  ...gettingStarted,
  ...peopleTree,
  ...recordsDocuments,
  ...measurementsLabs,
  ...hubs,
  ...supplements,
  ...nutritionSleep,
  ...exercise,
  ...careAdmin,
  ...remindersCalendar,
  ...sharing,
  ...privacySecurity,
  ...backupExport,
  ...integrations,
  ...settingsAccount,
];
