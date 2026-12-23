// Screening & prevention planner — the curated catalog + coverage math.
// TWIN: keep in lockstep with Android `ui/Screening.kt`.
// ↔ app/services/hubs/screening.py: catalog keys/labels/aliases + matchesDef for egress/archive.
//
// Privacy design: there is NO
// Tier-0 "screening kind" column and NO server-side plan endpoint. Which
// screening an event is lives in its encrypted title; the client matches the
// DECRYPTED events it already has against this catalog, and the hereditary
// tightening matches the decrypted hereditary-risk items — all client-side,
// so the host never learns which screenings apply to whom.

import type { CalendarEvent, HereditaryRiskItem } from "@/lib/types";

export interface ScreeningDef {
  key: string;
  /** Also the title "Schedule it" writes into the event — the match anchor. */
  label: string;
  description: string;
  sex: "male" | "female" | null;
  minAge: number;
  maxAge: number | null;
  /** Recall interval; 0 = a one-off (AAA). */
  intervalYears: number;
  /** Extra title substrings that count as this screening (lowercase). */
  aliases: string[];
  /** Hereditary-risk title substrings (lowercase) that suggest starting earlier. */
  hereditaryTriggers?: string[];
  /** Only surfaced by a condition hub that names it (e.g. diabetic eye/foot review) — kept out
   *  of the general Screening page, where it would suggest a diabetes-specific check to everyone. */
  conditionOnly?: boolean;
}

// Typical UK-programme shapes — deliberately conservative, always suffixed in the
// UI with "your local programme may differ; discuss timing with your doctor".
export const SCREENINGS: ScreeningDef[] = [
  {
    key: "cervical_smear",
    label: "Cervical screening (smear test)",
    description: "Checks the health of the cervix and prevents cervical cancer.",
    sex: "female",
    minAge: 25,
    maxAge: 64,
    intervalYears: 3,
    aliases: ["smear", "cervical"],
  },
  {
    key: "mammogram",
    label: "Breast screening (mammogram)",
    description: "X-ray check for early signs of breast cancer.",
    sex: "female",
    minAge: 50,
    maxAge: 70,
    intervalYears: 3,
    aliases: ["mammogram", "breast screening"],
    hereditaryTriggers: ["breast cancer", "brca"],
  },
  {
    key: "bowel_screening",
    label: "Bowel cancer screening",
    description: "A home stool test (FIT) for early signs of bowel cancer.",
    sex: null,
    minAge: 50,
    maxAge: 74,
    intervalYears: 2,
    aliases: ["bowel", "colonoscopy", "colorectal", "fit test"],
    hereditaryTriggers: ["colorectal cancer", "bowel cancer", "colon cancer", "lynch"],
  },
  {
    key: "psa_discussion",
    label: "Prostate (PSA) discussion",
    description: "An informed-choice conversation about PSA testing — not automatic.",
    sex: "male",
    minAge: 50,
    maxAge: null,
    intervalYears: 2,
    aliases: ["psa", "prostate"],
    hereditaryTriggers: ["prostate cancer", "brca"],
  },
  {
    key: "aaa_screen",
    label: "AAA screening (abdominal aortic aneurysm)",
    description: "A one-off ultrasound of the abdominal aorta.",
    sex: "male",
    minAge: 65,
    maxAge: 74,
    intervalYears: 0,
    aliases: ["aaa", "aortic", "aneurysm"],
  },
  {
    key: "dental_check",
    label: "Dental check-up",
    description: "Routine dental examination and recall.",
    sex: null,
    minAge: 2,
    maxAge: null,
    intervalYears: 1,
    aliases: ["dental", "dentist"],
  },
  {
    key: "eye_test",
    label: "Eye test (sight check)",
    description: "Routine sight test — also spots glaucoma and diabetes changes.",
    sex: null,
    minAge: 3,
    maxAge: null,
    intervalYears: 2,
    aliases: ["eye test", "sight test", "optician", "optometrist"],
  },
  {
    key: "bp_check",
    label: "Blood pressure check",
    description: "A routine blood-pressure review (NHS Health Check cadence).",
    sex: null,
    minAge: 40,
    maxAge: null,
    intervalYears: 5,
    aliases: ["blood pressure check", "health check"],
  },
  // --- Condition-specific annual reviews (surfaced only on the hubs that name them) ---------
  // Diabetes annual review (T1D + T2D): the booking-only checks the hub doesn't already cover
  // via labs/vitals. Age/sex are permissive — the hub already gates by "has this condition".
  // Disjoint aliases so they never collide with the generic `eye_test`.
  {
    key: "diabetic_eye_screening",
    label: "Diabetic eye screening (retinopathy)",
    description: "Annual retinal photography for diabetic retinopathy — separate from a sight test.",
    sex: null,
    minAge: 0,
    maxAge: null,
    intervalYears: 1,
    aliases: ["retinopathy", "diabetic eye", "retinal screening"],
    conditionOnly: true,
  },
  {
    key: "diabetic_foot_check",
    label: "Diabetic foot check",
    description: "Annual foot exam for sensation and circulation to catch problems early.",
    sex: null,
    minAge: 0,
    maxAge: null,
    intervalYears: 1,
    aliases: ["foot check", "foot assessment", "podiatry", "podiatrist", "monofilament"],
    conditionOnly: true,
  },
  {
    key: "urine_acr",
    label: "Urine ACR (kidney check)",
    description: "Annual urine albumin:creatinine ratio to monitor for diabetic kidney disease.",
    sex: null,
    minAge: 0,
    maxAge: null,
    intervalYears: 1,
    aliases: ["urine acr", "albumin creatinine", "microalbumin", "acr test", "kidney check"],
    conditionOnly: true,
  },
  // IBD (Crohn's, ulcerative colitis) reviews. The interval is a middle value: the IBD team
  // sets 1, 3 or 5 years by risk, which the description says.
  {
    key: "ibd_surveillance_colonoscopy",
    label: "IBD surveillance colonoscopy",
    description: "For Crohn's or colitis affecting the large bowel, usually from 8 years after symptoms began. Your IBD team sets how often.",
    sex: null,
    minAge: 0,
    maxAge: null,
    intervalYears: 3,
    aliases: ["colonoscopy", "chromoendoscopy", "ibd surveillance"],
    conditionOnly: true,
  },
  {
    key: "bone_density_scan",
    label: "Bone density scan (DEXA)",
    description: "Checks for thinning bones after long or repeated courses of steroids. Your IBD team decides if you need one.",
    sex: null,
    minAge: 0,
    maxAge: null,
    intervalYears: 0,
    aliases: ["dexa", "dxa", "bone density"],
    conditionOnly: true,
  },
];

/** Every event, not the server's default last year of them: most screenings recur less often than
 *  that, and one done two years ago is still the last one. TWIN: Android/iOS. */
export const SCREENING_EVENTS_START = "1900-01-01";

/** Someone who has died, with nothing done on record. TWIN: Android/iOS. */
export const NO_PAST_SCREENINGS = "No past screenings on record.";

/** The general Screening page's set — everything except condition-only reviews, which are
 *  surfaced through the matching condition hub instead. */
export const GENERAL_SCREENINGS = SCREENINGS.filter((d) => !d.conditionOnly);

export type ScreeningState =
  | "overdue"
  | "due"
  | "scheduled"
  /**
   * Applicable, but nothing completed and nothing booked — so there is no date to derive a recall
   * from. "due" here was a clinical claim invented from the absence of evidence.
   * TWIN: Android `ScreeningState.NO_RECORD`, iOS `.NO_RECORD`.
   */
  | "no_record"
  | "done"
  /** Done, by someone who has since died: a fact on their record, with nothing planned after it.
   *  TWIN: Android `ScreeningState.PAST`, iOS `.PAST`. */
  | "past"
  | "not_applicable";

export interface ScreeningStatus {
  def: ScreeningDef;
  state: ScreeningState;
  /** Most recent completed occurrence date (YYYY-MM-DD), if any. */
  lastDone: string | null;
  /** When the next one is suggested (lastDone + interval), if computable. */
  nextDue: string | null;
  /** A future scheduled event already covers it. */
  scheduledFor: string | null;
  /** Suggest-only earlier-start note from first-degree hereditary risk. */
  hereditaryNote: string | null;
}

function ageOf(member: { birth_date?: string | null; birth_year?: number | null }, today: string): number | null {
  if (member.birth_date) {
    const b = new Date(`${member.birth_date}T12:00:00`);
    const t = new Date(`${today}T12:00:00`);
    let years = t.getFullYear() - b.getFullYear();
    if (t.getMonth() < b.getMonth() || (t.getMonth() === b.getMonth() && t.getDate() < b.getDate())) {
      years -= 1;
    }
    return years;
  }
  if (member.birth_year) return Number(today.slice(0, 4)) - member.birth_year;
  return null;
}

const matchesDef = (title: string, def: ScreeningDef): boolean => {
  const t = title.toLowerCase();
  if (t.includes(def.label.toLowerCase())) return true;
  return def.aliases.some((a) => t.includes(a));
};

// Pure calendar math (no Date/UTC round-trip — that shifted a day in UTC+13/+14 and
// rolled Feb 29 to Mar 1): add years, clamping the day like Android LocalDate.plusYears.
const addYears = (day: string, years: number): string => {
  const [y, m, d] = day.split("-").map(Number);
  const ny = y + years;
  const daysInMonth = new Date(Date.UTC(ny, m, 0)).getUTCDate();
  const nd = Math.min(d, daysInMonth);
  return `${ny}-${String(m).padStart(2, "0")}-${String(nd).padStart(2, "0")}`;
};

/**
 * Coverage per screening for one person, from their decrypted events. An event
 * counts when its (decrypted) title matches the catalog entry and its type is a
 * screening-ish one; completed = done, future scheduled = covered. Someone who has died gets no
 * plan: what they had done is `past`, everything else `not_applicable`.
 */
export function screeningPlan(
  member: {
    sex: string | null;
    birth_date?: string | null;
    birth_year?: number | null;
    is_deceased?: boolean | null;
  },
  events: CalendarEvent[],
  hereditary: HereditaryRiskItem[],
  today: string,
  // Which catalog subset to plan over. The general page passes GENERAL_SCREENINGS; a condition
  // hub passes only the entries it names. Defaults to the full catalog.
  defs: ScreeningDef[] = SCREENINGS,
): ScreeningStatus[] {
  const age = ageOf(member, today);
  return defs.map((def) => {
    const applicable =
      age != null &&
      age >= def.minAge &&
      (def.maxAge == null || age <= def.maxAge) &&
      (def.sex == null || member.sex === def.sex);

    const mine = events.filter(
      (e) => ["screening", "test", "appointment"].includes(e.event_type) && matchesDef(e.title, def),
    );
    const doneDates = mine
      .filter((e) => e.status === "completed")
      .map((e) => e.completed_on ?? e.scheduled_for)
      .sort();
    const lastDone = doneDates.length ? doneDates[doneDates.length - 1] : null;
    if (member.is_deceased) {
      const state = lastDone ? "past" : "not_applicable";
      return { def, state, lastDone, nextDue: null, scheduledFor: null, hereditaryNote: null };
    }
    const scheduled = mine
      .filter((e) => e.status === "scheduled" && e.scheduled_for >= today)
      .map((e) => e.scheduled_for)
      .sort();
    const scheduledFor = scheduled[0] ?? null;

    const hereditaryNote =
      def.hereditaryTriggers &&
      hereditary.some(
        (h) =>
          (h.degree ?? 99) === 1 &&
          def.hereditaryTriggers!.some((trig) => h.title.toLowerCase().includes(trig)),
      )
        ? "A first-degree relative has a related condition — guidelines often suggest starting earlier; discuss timing with your doctor."
        : null;

    let state: ScreeningState;
    let nextDue: string | null = null;
    if (!applicable && !lastDone && !scheduledFor) {
      state = "not_applicable";
    } else if (def.intervalYears === 0) {
      // One-off: done once = done forever.
      state = lastDone ? "done" : scheduledFor ? "scheduled" : "no_record";
    } else if (lastDone) {
      nextDue = addYears(lastDone, def.intervalYears);
      state = scheduledFor ? "scheduled" : nextDue <= today ? "overdue" : "done";
    } else {
      // No completed date to count from: "due" would be a recall this catalog cannot know has
      // been issued. Say what is true — we have nothing recorded either way.
      state = scheduledFor ? "scheduled" : "no_record";
    }
    return { def, state, lastDone, nextDue, scheduledFor, hereditaryNote };
  });
}
