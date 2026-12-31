import Foundation

// Port of android ui/help/HelpContent.kt (part 2 of 2 — split to keep files reviewable;
// part 1 is HelpContent.swift, which defines the Block/HelpArticle types, HelpRoutes,
// HELP_CATEGORIES and the first seven category arrays). This file holds the remaining
// categories plus the HELP_ARTICLES aggregate, the lookup helpers, and searchHelp.

// --- Reminders & calendar ----------------------------------------------------

private let remindersCalendar: [HelpArticle] = [
    HelpArticle(
        slug: "calendar",
        category: "reminders-calendar",
        title: "Your calendar",
        summary: "See everyone's appointments, tests and vaccinations in one place, and act on them with a tap.",
        keywords: [
            "calendar", "appointment", "appointments", "test", "vaccination",
            "schedule", "events", "agenda",
        ],
        body: [
            .Para(
                "Your calendar is a month grid of everyone's events — appointments, tests, vaccinations and " +
                    "recurring reminders — across every person you track. Each person gets their own colour dot, so " +
                    "you can see at a glance whose day is busy. Days with more than three events show a \"+N more\" " +
                    "link that opens a list for that day."
            ),
            .Heading("Add an event"),
            .Para(
                "Use \"Add event\" to record an appointment, lab test or vaccination. Give it a date, pick the " +
                    "person and type, and optionally add a title, notes or location. " +
                    "Your medical data is encrypted with a key unique to your family."
            ),
            .Heading("Open an event"),
            .Para(
                "Tap any event to open its details, where you can mark it done, cancelled or missed, reschedule " +
                    "it to a future date, delete it, or jump to the person it belongs to."
            ),
            .Callout(
                .TIP,
                "See \"Appointments: attended, missed, rescheduled\" for what each outcome does, and how " +
                    "recurring events roll forward."
            ),
            .Action("Open your calendar", HelpRoutes.CALENDAR),
        ]
    ),
    HelpArticle(
        slug: "create-reminder",
        category: "reminders-calendar",
        title: "Create a recurring reminder",
        summary: "Set up a repeating nudge to log a measurement, take a supplement or record your sleep.",
        keywords: [
            "reminder", "reminders", "recurring", "repeat", "every day",
            "weekly", "weekday", "nudge", "log",
        ],
        body: [
            .Para(
                "A reminder is a repeating event that nudges you to log something regularly — a blood-pressure " +
                    "reading, a daily supplement, or last night's sleep. The Reminders tab collects all of yours in " +
                    "one agenda, with your coming appointments."
            ),
            .Steps(
                [
                    "Open Reminders, press Add reminder and choose for whom and what it is for: a medication, a supplement, an appointment, a measurement, sleep or something custom. A medication or supplement opens its own schedule, where you set its dose times.",
                    "Set the repeat: every N days, weeks, months or years. For weekly reminders you can also pick specific weekdays — for example Monday, Wednesday and Friday.",
                    "Choose an end condition if you want one: never, stop on a date, or stop after a set number of occurrences.",
                ]
            ),
            .Para(
                "Once it's running, the reminder appears on your calendar and pops up in the bell when it's due. " +
                    "Logging the thing it's about — a reading, a supplement dose — never resolves or advances the " +
                    "reminder itself: that day's reminder clears on its own once the day's reading (or all of the " +
                    "day's doses) is logged, and the reminder moves on to its next due day by itself, so you rarely " +
                    "have to dismiss anything by hand. A custom reminder has nothing to log, so mark it done yourself."
            ),
            .Para(
                "Turn any reminder on or off with the switch beside it in the list; an appointment stays on your calendar when its reminder is off."
            ),
            .Callout(
                .NOTE,
                "Supplement reminders come from a supplement's own schedule: one per dose time (for example 8am " +
                    "and 8pm), on the days it's due, at that clock time in the schedule's time zone. See " +
                    "\"Notifications and the bell\"."
            ),
            .Action("Go to reminders", HelpRoutes.REMINDERS),
            .Action("Add a supplement", HelpRoutes.SUPPLEMENTS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "notifications",
        category: "reminders-calendar",
        title: "Notifications and the bell",
        summary: "Reminders show up in the bell when they're due and tidy themselves up after you read them.",
        keywords: [
            "notification", "notifications", "bell", "alert", "due",
            "supplement reminder", "mark taken", "dismiss",
        ],
        body: [
            .Para(
                "The bell in the top bar is where due reminders and family-history nudges land. A badge shows " +
                    "how many are unread, and new ones arrive live — you don't need to refresh."
            ),
            .Heading("What shows up"),
            .Bullets(
                [
                    "Reminders — an appointment, test or recurring log that has entered its reminder window.",
                    "Family-history nudges — a gentle \"consider discussing with your doctor\" note when a close relative in a connected family logs a hereditary condition.",
                ]
            ),
            .Callout(
                .NOTE,
                "Notifications never store your sensitive text. The message you see is composed on your device " +
                    "from data you've already unlocked."
            ),
            .Heading("They clear themselves"),
            .Para(
                "Once you've read a notification, it disappears on its own about 24 hours later — so the bell " +
                    "self-clears instead of piling up. Anything still unread stays put until you look at it."
            ),
            .Heading("Dose reminders"),
            .Para(
                "Tapping a medication or supplement reminder, or a dose that is due on Today, shows whose dose it " +
                    "is and the exact regimen. Choose Taken now, Taken earlier, or a different dose to change the time " +
                    "or amount, Remind me in an hour, or Skip this dose if you are not taking it. Nothing is logged until " +
                    "you choose. A skipped dose stops its reminder and counts as not taken. Tapping the phone's own " +
                    "notification opens the same sheet, and lists every dose that is due. A reminder with a dose time " +
                    "arrives at that time in the schedule's time zone, not at the start of the day."
            ),
            .Action("Open supplements", HelpRoutes.SUPPLEMENTS),
        ]
    ),
    HelpArticle(
        slug: "event-outcomes",
        category: "reminders-calendar",
        title: "Appointments: attended, missed, rescheduled",
        summary: "Record what happened to each appointment, and let recurring events roll forward either way.",
        keywords: [
            "outcome", "attended", "completed", "missed", "no-show",
            "cancelled", "reschedule", "recurring",
        ],
        body: [
            .Para(
                "Every appointment, test or vaccination starts as scheduled. When it's over, tell the app what " +
                    "happened so your history is accurate and follow-ups don't slip."
            ),
            .Heading("Mark the outcome"),
            .Para("Open the event from your calendar and choose:"),
            .Bullets(
                [
                    "Attended — you went; the event is marked completed.",
                    "Cancelled — it didn't go ahead.",
                    "Missed — it was a no-show.",
                ]
            ),
            .Para(
                "A past event that's still marked scheduled prompts you with \"what happened?\" so nothing is " +
                    "left ambiguous. Resolved events move into your Past agenda, each badged with its outcome."
            ),
            .Callout(
                .TIP,
                "Recurring events roll the series forward regardless of outcome — a missed or cancelled " +
                    "occurrence still spawns the next one, so a series never stalls just because you skipped one."
            ),
            .Heading("Reschedule"),
            .Para(
                "Need to move an appointment? Reschedule clones it to a future date, keeping its title, notes " +
                    "and reminders, so you don't have to type it all again. " +
                    "Reschedule is unavailable for events linked to a document, a treatment course or a medication or supplement schedule."
            ),
            .Para(
                "Supplement and measurement reminders are different: logging a dose or reading never resolves or " +
                    "advances them. Each one moves on to its next due day by itself, and a day's reminder clears once " +
                    "that day's reading — or all of that day's doses — is logged. See \"Notifications and the bell\"."
            ),
            .Action("Open your calendar", HelpRoutes.CALENDAR),
        ]
    ),
    HelpArticle(
        slug: "screening-planner",
        category: "reminders-calendar",
        title: "The screening planner",
        summary: "See which routine screenings apply by age and sex, what's due, and schedule them.",
        keywords: [
            "screening", "smear", "mammogram", "bowel", "psa", "dental", "eye test", "prevention",
        ],
        appRoute: HelpRoutes.SCREENING,
        body: [
            .Para(
                "The Screening screen (under Records) lists the routine screenings that typically " +
                    "apply to a person by age and sex — smear tests, mammograms, bowel screening, PSA " +
                    "discussions, AAA, dental and eye checks — and whether each is due, overdue, booked, " +
                    "or up to date based on your own calendar history."
            ),
            .Heading("What counts"),
            .Para(
                "Only an event with the type Screening and an answer to \"Which screening?\" counts. Other " +
                    "appointments never do, whatever their title. To record one you have already had, add it " +
                    "to the calendar with its date, choose the screening, then mark it as attended."
            ),
            .Heading("Schedule one"),
            .Para(
                "Schedule creates a calendar event marked as that screening (with a 30-day reminder) that " +
                    "repeats on the screening's usual recall interval — completing it rolls the series forward like " +
                    "any recurring event."
            ),
            .Heading("Family history"),
            .Para(
                "If a first-degree relative has a related hereditary condition on record, the planner " +
                    "adds a gentle note that guidelines often suggest starting earlier — a question to " +
                    "raise with your doctor, never a diagnosis. Matching happens on your device over " +
                    "already-decrypted records; there is no server-side list of who needs what."
            ),
            .Action("Open the screening planner", HelpRoutes.SCREENING),
        ]
    ),
]

// --- Care team & admin ---------------------------------------------------------

private let careAdmin: [HelpArticle] = [
    HelpArticle(
        slug: "treatment-cycles",
        category: "care-admin",
        title: "Track a treatment cycle (chemo / biologics)",
        summary: "Cycle-based regimens with an at-a-glance current cycle/day and infusion-day reminders.",
        keywords: [
            "treatment", "chemo", "chemotherapy", "biologic", "infusion",
            "cycle", "folfox", "regimen", "injection",
        ],
        appRoute: HelpRoutes.TREATMENTS,
        body: [
            .Para(
                "Treatment cycles tracks cycle-based therapy — chemo, biologics, infusions. Enter " +
                    "the regimen, its start date, the cycle length, and how many cycles are planned; " +
                    "the page then shows the current cycle and day at a glance (\"C3D8\" — cycle 3, " +
                    "day 8 of a 14-day cycle), and marks the course complete when it's done."
            ),
            .Para(
                "Press the bell on an active regimen to add infusion-day reminders to the calendar — " +
                    "one on day 1 of each cycle, capped at the number of cycles planned. Log " +
                    "side-effects as Episodes and injection sites as doses."
            ),
            .Callout(
                .NOTE,
                "A regimen name can reveal sensitive health information, so it is encrypted and kept out of stored " +
                    "reminder and notification text."
            ),
            .Action("Go to Treatment cycles", HelpRoutes.TREATMENTS),
        ]
    ),
    HelpArticle(
        slug: "care-team",
        category: "care-admin",
        title: "Keep a care team directory",
        summary: "Doctors, clinics and pharmacies — specialties, phone numbers and notes in one place.",
        keywords: [
            "doctor", "gp", "clinic", "pharmacy", "specialist", "care team", "provider", "contact",
        ],
        body: [
            .Para(
                "The Care team page lists everyone who looks after your family. Add your GP and " +
                    "pharmacy once for the whole family, and tie a specialist to the person they treat."
            ),
            .Steps(
                [
                    "Open Care team and choose Add provider.",
                    "Give the provider a name, and optionally a specialty, phone, email and address.",
                    "Pick Whole family or a specific person under \"Mainly for\".",
                ]
            ),
            .Para(
                "Providers group by specialty, phone numbers are tap-to-call, and the directory is " +
                    "searchable from the global search."
            ),
            .Callout(
                .NOTE,
                "A provider's specialty can reveal a diagnosis, so everything about a provider — name, specialty, " +
                    "contact details — is encrypted at rest. The server decrypts these details through an audited process " +
                    "when you view them."
            ),
            .Action("Open Care team", HelpRoutes.CARE_TEAM),
        ]
    ),
    // Three-way twin: shared/src/help/content/care-admin.tsx ↔ Android ui/help/HelpContent.kt (pinned by
    // web/src/pages/helpDeletionCopy.test.tsx).
    HelpArticle(
        slug: "insurance-wallet",
        category: "care-admin",
        title: "Track insurance policies & renewals",
        summary: "Policy and member numbers at hand, with a renewal countdown and a yearly reminder.",
        keywords: ["insurance", "policy", "member number", "renewal", "cover", "claim"],
        appRoute: HelpRoutes.INSURANCE,
        body: [
            .Para(
                "The Insurance page stores the insurer, policy and member numbers, coverage notes, and who it covers. " +
                    "Set the renewal date to get a countdown badge — and press the bell icon on a policy to add a yearly " +
                    "renewal reminder to the calendar."
            ),
            .Callout(
                .NOTE,
                "Policy and member numbers are encrypted; only the renewal date is visible to the " +
                    "server, so it can drive the countdown without learning who insures you. " +
                    "Insurance details are never fed to the AI assistant."
            ),
            .Para(
                "Forwarded a bill, receipt or an explanation of benefits to your Inbox? Add it as an " +
                    "expense or a claim when you file it, and the file stays attached."
            ),
            .Action("Open Insurance", HelpRoutes.INSURANCE),
        ]
    ),
    HelpArticle(
        slug: "newborn-log",
        category: "care-admin",
        title: "Log newborn care — feeds, pumping, nappies",
        summary: "One-tap logging with a running nursing timer, daily totals, and the gap since the last feed.",
        keywords: [
            "newborn", "baby", "nursing", "breastfeeding", "bottle", "pump", "diaper", "nappy", "feed",
        ],
        body: [
            .Para(
                "The Newborn page (under Reproductive health) is built for quick logging of feeds, pumping and " +
                    "nappies. Select the baby with the person switcher first."
            ),
            .Bullets(
                [
                    "Nurse · left / right starts a running timer — tap Finish when done and the duration is kept.",
                    "Bottle / pump asks only for the volume.",
                    "Nappy logs wet, dirty or both in one tap.",
                ]
            ),
            .Para(
                "The tiles above the history show the gap since the last feed and today's totals; " +
                    "each day's entries group together so you can answer \"how many feeds " +
                    "yesterday?\" at a glance."
            ),
            .Action("Open the newborn log", HelpRoutes.NEWBORN),
        ]
    ),
    HelpArticle(
        slug: "data-quality",
        category: "care-admin",
        title: "Review gaps in your records",
        summary: "Check recent entries, document-processing problems and missing profile information.",
        keywords: ["data quality", "completeness", "stale", "missing", "console", "freshness"],
        body: [
            .Para(
                "Data quality shows gaps in your records: the most recent entry per person per domain, documents " +
                    "stuck or failed in parsing, overdue calendar events, and people missing a sex or birth year (which " +
                    "screening and growth features rely on). It also lists dates of birth or passing that can't be right, " +
                    "and anyone recorded as their own ancestor."
            ),
            .Callout(
                .NOTE,
                "This console is built entirely from unencrypted scheduling metadata — opening it never decrypts any " +
                    "health data."
            ),
            .Action("Open Data quality", HelpRoutes.DATA_QUALITY),
        ]
    ),
    HelpArticle(
        slug: "year-in-review",
        category: "care-admin",
        title: "See your year in review",
        summary: "An annual summary — workouts, episodes, appointments, adherence — composed on your device.",
        keywords: ["year", "review", "annual", "summary", "report", "highlights"],
        appRoute: HelpRoutes.YEAR_REVIEW,
        body: [
            .Para(
                "Year in review summarises the last 12 months for one person: workouts and total " +
                    "training time, episodes and their trend, appointments attended, sleep nights " +
                    "logged, questionnaires taken, and current medication adherence."
            ),
            .Para(
                "Everything is computed on your device from your decrypted records at the moment " +
                    "you open the page — nothing is precomputed or stored."
            ),
            .Action("Open Year in review", HelpRoutes.YEAR_REVIEW),
        ]
    ),
]

// --- Sharing & connections ---------------------------------------------------

private let sharing: [HelpArticle] = [
    HelpArticle(
        slug: "connect-families",
        category: "sharing",
        title: "Connect with another family",
        summary: "Link two separate families through two-sided consent so you can build a shared health tree without ever sharing keys.",
        keywords: ["connect", "connection", "relative", "family", "request", "consent", "link units"],
        body: [
            .Para(
                "Your family and a relative's family are separate, independently encrypted units. Connecting " +
                    "them lets you build a combined family tree and, optionally, exchange hereditary awareness — but " +
                    "the two families never share encryption keys. Nobody can read the other family's health records just " +
                    "because you are connected."
            ),
            .Heading("What connecting shows"),
            .Para(
                "Connecting shares no health records. Neither family sees the other's people until one of them offers " +
                    "to link a person: the other family then sees that person's name and birth year before it answers. " +
                    "Either family can disconnect later, but what has already been seen can't be taken back."
            ),
            // Connection-code lifecycle/share copy: shared/src/help/content/sharing.tsx ↔
            // Android ui/help/HelpContent.kt; frozen share sentence: connection_codes_v1.json.
            .Heading("How to connect"),
            .Para(
                "An owner or admin can create a connection code on the Connections page. It expires after 30 days. Replacing it or stopping sharing makes it stop working immediately. Existing connections and requests stay in place."
            ),
            .Para(
                "Share this code with a relative. It lets them request a connection. You still choose whether to accept."
            ),
            .Steps(
                [
                    "Open Connections, create a code and copy it, or ask your relative for theirs.",
                    "Paste, scan or type the relative's code and send a connection request.",
                    "The other family sees the request and accepts (or rejects) it. Once accepted, the connection is live.",
                ]
            ),
            .Para("You may be asked to confirm it's you first, with your password or a passkey."),
            .Callout(
                .NOTE,
                "A connection links the two families, but it does not yet say who is who. The next step is to " +
                    "link relatives across families so the shared tree can appear."
            ),
            .Para(
                "Either side can disconnect at any time. You choose, separately, whether their people stay in " +
                    "your tree and whether to take back the records you shared with them; records they shared with " +
                    "you stay until they take them back. Any emergency access between the two families ends in both " +
                    "directions."
            ),
            .Action("Open Connections", HelpRoutes.CONNECTIONS),
        ]
    ),
    HelpArticle(
        slug: "link-relatives",
        category: "sharing",
        title: "Link relatives across families",
        summary: "Once connected, confirm which person in your tree is the same person in theirs so the combined family tree appears.",
        keywords: ["link", "relative", "member link", "tree", "identity", "confirm", "match"],
        body: [
            .Para(
                "After two families are connected, you tell the app which people are the same person across both " +
                    "trees. For example, your \"Brother\" entry and your brother's own \"self\" entry in his family " +
                    "are one and the same. This is what merges the two trees into one shared view."
            ),
            .Heading("What linking shows"),
            .Para(
                "While your families are linked, your family tree shows everyone in their family — sex, birth year, " +
                    "whether they've died, how they're related, and their names unless only their own family can " +
                    "read them — and everyone with access to their " +
                    "family sees everyone in yours. From families linked only through them, you see just the close " +
                    "blood relatives of people in your family, and families that their family is linked with, now or " +
                    "later, see the people in yours who are their close blood relatives. After linking, a condition " +
                    "recorded for someone can be shared automatically with a linked family that holds a blood " +
                    "relative of theirs. By default this covers only hereditary conditions and only a parent, " +
                    "child or sibling; the recording family's sharing settings can turn it off, or extend it to " +
                    "more distant relatives and to other records. Records marked private are never shared. Very " +
                    "large networks show the closest linked families first."
            ),
            .Heading("Linking is two-sided"),
            .Steps(
                [
                    "On the Connections page, open the accepted connection and find the \"Linked people\" panel.",
                    "Propose a link: pick one of your people. The other family sees their name and birth year.",
                    "The other family gets a notification, picks who that is among their own people, and confirms. Once both sides agree, the link is set.",
                ]
            ),
            .Para(
                "If the relative you need isn't in your tree yet, you can add them inline while linking. After " +
                    "two or more families are linked, the combined family tree appears as a single connected view."
            ),
            .Callout(
                .TIP,
                "Confirmed links are also the gate for hereditary awareness: a link tells the app which people " +
                    "are blood relatives across families, which unblocks automatic family-history sharing between the " +
                    "right people."
            ),
            .Action("Open Connections", HelpRoutes.CONNECTIONS),
        ]
    ),
    HelpArticle(
        slug: "share-document",
        category: "sharing",
        title: "Share a document with a doctor",
        summary: "Create a temporary, password-protected link to a document that a doctor can open without an account.",
        keywords: [
            "document", "share link", "doctor", "physician", "password",
            "email", "revoke", "temporary",
        ],
        body: [
            .Para(
                "You can create a temporary link to any single document (a scan, a lab PDF, a report) that a " +
                    "doctor can open without a DossierMD account. Your device encrypts the file before it is shared, " +
                    "every access is logged, and you can revoke the link at any time."
            ),
            .Heading("Create a link"),
            .Steps(
                [
                    "On Documents, tap the share icon on the document's row.",
                    "Choose how long the link should stay valid (1 to 90 days).",
                    "Create the link, then copy it and send it to the recipient yourself. DossierMD does not email it for you.",
                ]
            ),
            .Para("You may be asked to confirm it's you first, with your password or a passkey."),
            .Callout(
                .WARNING,
                "Links are password-protected by default: a one-time password is generated that the recipient " +
                    "must enter to open the link — a second layer beyond the unguessable URL. The password is shown " +
                    "only once at creation, so copy it right away and give it to the recipient by a text or a call."
            ),
            .Para(
                "Each document lists its active links with view counts, and a revoke button. A revoked or " +
                    "expired link stops working immediately. To share a person's broader profile rather than one " +
                    "file, use a health report link instead."
            ),
            .Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ]
    ),
    HelpArticle(
        slug: "physician-report",
        category: "sharing",
        title: "Share a health report with a physician",
        summary: "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page.",
        keywords: [
            "report", "physician", "doctor", "share", "share with doctor", "doctor report", "sections", "records",
            "labs", "hereditary", "password", "relative", "name", "anonymise",
            "anonymize", "pseudonymise", "third party", "privacy", "gdpr",
        ],
        body: [
            .Para(
                "A report link shares an assembled, read-only summary of one person's profile with a doctor — " +
                    "and you decide exactly what they see. Like document links, it opens in the browser with no " +
                    "account needed, and you can revoke it anytime."
            ),
            .Heading("Pick what to include"),
            .Para(
                "When you create the link you choose which sections appear: profile, records, measurements, " +
                    "labs, hereditary risk, supplements, and documents (document titles and dates only — to share a " +
                    "file itself, hand out a document share link). Leaving everything selected shares the full report."
            ),
            // Copy twin of shared/src/help/content/sharing.tsx ↔ Android ui/help/HelpContent.kt.
            // The one sanctioned difference is the native renderer hold below.
            .Heading("Share with a doctor"),
            .Para(
                "Start from any of three places: Reports, Sharing & access, or a person's page. Each one " +
                    "opens the same \"Share with a doctor\" steps."
            ),
            .Steps(
                [
                    "Person: choose who the report is about.",
                    "Sections: tick what to include, and set how long the link stays valid.",
                    "Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.",
                    "Delivery: create a protected link, or print or save a PDF.",
                ]
            ),
            .Para("Copy the link and send it yourself. Give the password separately, by a text or a call."),
            .Callout(
                .NOTE,
                "Use the web app to review and share this report. You can still manage existing links here."
            ),
            .Para("You may be asked to confirm it's you first, with your password or a passkey."),
            .Callout(
                .WARNING,
                "Report links are password-protected by default, and the password is shown only once. Copy it " +
                    "before you close the dialog, then give it to the recipient by a text or a call."
            ),
            .Heading("The hereditary section shares your relatives' data"),
            .Para(
                "The hereditary risk section is different from the rest of the report: it is not about the " +
                    "patient, it is about their blood relatives — conditions you recorded for a parent, sibling, " +
                    "grandparent, and so on. When you include it, you are sharing a third party's health " +
                    "information with a clinician, on their behalf."
            ),
            .Para(
                "To minimise that, DossierMD drops relatives' names from the shared report. A doctor sees the " +
                    "relationship and the condition (for example \"Brother · Type 2 diabetes, onset 2019\") but not " +
                    "who the brother is — the name carries no clinical value, since family history is meaningful by " +
                    "relationship, condition, and age of onset, not by identity."
            ),
            .Callout(
                .NOTE,
                "Removing names does not anonymise family history. Relationships and conditions may still identify a " +
                    "relative to someone who knows your family. For example, \"Brother has Huntington's\" can identify the " +
                    "brother in a family with one sibling. Removing names reduces the information shared, but the " +
                    "relationships that make family history useful can still reveal identity."
            ),
            .Para(
                "Consider your relatives' consent and the scope of what you share. The hereditary section is opt-in — " +
                    "it is included only if you tick it — and the review reminds you that you are sharing on your " +
                    "relatives' behalf. As with every share, the link is short-lived, password-protected, and fully " +
                    "audited, and conditions a relative marked as private (excluded from processing) never leave. Only " +
                    "include the hereditary section when it is clinically relevant and you are comfortable sharing that " +
                    "family information."
            ),
            .Heading("Four kinds of access"),
            .Bullets(
                [
                    "Reports: Choose parts of one person’s record to show a doctor, as a protected link or a printed copy.",
                    "Connections: Connect separate family accounts to share the records and family-history details you choose.",
                    "Users and logins: Give someone their own sign-in to this family’s records, with the role you choose.",
                    "Scheduled reports: Send a fresh protected report link automatically; each link remains active until it expires or you revoke it.",
                ]
            ),
            .Action("Go to People", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "auto-share",
        category: "sharing",
        title: "Automatic family-history sharing",
        summary: "Understand when hereditary records are shared with connected families and how family-history alerts work.",
        keywords: [
            "auto-share", "hereditary", "family history", "nudge", "alert",
            "settings", "policy", "first-degree",
        ],
        body: [
            .Para(
                "When a condition is marked as hereditary, DossierMD can share its record with connected families " +
                    "that contain close blood relatives. The default policy enables sharing of hereditary records with " +
                    "first-degree relatives, but nothing is shared until a connection is accepted and the relevant people " +
                    "are confirmed as linked. Review or change the policy in Settings before linking families."
            ),
            .Heading("What it does"),
            .Para(
                "Automatic sharing creates a shared copy of an eligible record, so the receiving family can read its " +
                    "condition details. Private or processing-excluded records are never automatically shared. " +
                    "Separately, family-history alerts can notify first-degree relatives to consider discussing their " +
                    "history with a doctor. The alert itself is generic; condition details are available only if the " +
                    "record has also been shared."
            ),
            .Heading("When alerts are sent"),
            .Para("A family-history alert requires all of the following:"),
            .Bullets(
                [
                    "The two families have an accepted connection.",
                    "The relative is a confirmed link across families.",
                    "They are a first-degree blood relative — spouses and in-laws are excluded.",
                    "They have opted in to family-history alerts (on by default, toggleable in their own Settings).",
                ]
            ),
            .Callout(
                .NOTE,
                "Awareness alerts are separate from sharing actual data. To send a doctor a real file or " +
                    "summary, use a document link or a physician report link."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "sharing-a-hub",
        category: "sharing",
        title: "Printing a hub for your clinician",
        summary: "Print one hub, or save it as a PDF, for an appointment.",
        keywords: ["print", "pdf", "hub", "clinician", "doctor", "appointment", "share"],
        body: [
            .Para("Open a hub in the web app and choose Print. You get that hub over the window you're looking at, ready to print or save as a PDF."),
            .Para("A hub can't be shared as a link. To give a clinician a link, share a health report instead."),
            .Heading("What is left out"),
            .Para("Journals are never printed, and anything you've marked private is left out. The page lists what was left out on screen, not on paper. A hub linked to a condition you've marked private can't be printed, because its title could name the condition."),
            .Action("Open condition hubs", HelpRoutes.HUBS),
        ]
    ),
    HelpArticle(
        slug: "break-glass",
        category: "sharing",
        title: "Break-glass emergency access",
        summary: "Let a connected family request an emergency copy of your profile — with a veto window you control.",
        keywords: ["break glass", "emergency", "break-glass", "incapacitated", "next of kin", "veto", "emergency access"],
        body: [
            .Para(
                "Break-glass provides delayed emergency access through your connections. You pre-authorise a connected family to request an emergency copy of a person's profile if you can't respond — and you choose the family, the sections they can receive, and a veto window before anything is released."
            ),
            .Steps([
                "On an accepted connection, under Emergency access, press Grant.",
                "Pick whose profile, which sections, a veto window (how long you have to decline a request), and how long the released link stays valid.",
                "Optionally turn on Include private items — otherwise records and documents you marked private stay out of the emergency report.",
            ]),
            .Para(
                "When the other family requests access, you're notified and can decline during the window. If you don't, an emergency report link is created and shared with them, and the whole exchange — request, veto, release — is recorded in your activity log. You can revoke a grant, or the released link, at any time."
            ),
            .Para(
                "Only an owner or admin of the requesting family can ask for emergency access or receive the released link. If that link gets lost, they can get a new one while your grant is active and you haven't revoked or narrowed it — the old link stops working and the expiry doesn't change. Disconnecting the two families ends emergency access in both directions: released links stop working."
            ),
            .Para(
                "Changing a grant after a link was released: taking out a section, or turning off Include private items, also ends a released link that included them — you're asked first. Adding sections or changing the veto window leaves the link as it is. The other family's request history keeps showing what was actually released."
            ),
            .Callout(.NOTE, "Access requires a grant you created in advance, and genetic data is never included in an emergency report, even with \"include private\" on."),
            .Action("Open Connections", HelpRoutes.CONNECTIONS),
        ]
    ),
]

// --- Privacy & security ------------------------------------------------------

private let privacySecurity: [HelpArticle] = [
    HelpArticle(
        slug: "how-encryption-works",
        category: "privacy-security",
        title: "How encryption works",
        summary: "Medical details are encrypted with keys unique to your family. Your devices hold the keys, and the server uses one only while your request supplies it.",
        keywords: ["encryption", "AES", "key", "envelope", "DEK", "privacy", "zero knowledge", "security"],
        body: [
            .Para(
                "DossierMD is built so your sensitive health details are unreadable at rest. Your medical fields are encrypted with AES-256-GCM under keys that are unique to your family, and your devices hold those keys. The server stores no copy it can open on its own."
            ),
            .Heading("The keys"),
            .Bullets(
                [
                    "Your family's keys. One key encrypts your conditions, medications, notes, lab values and document files. A second key encrypts the items you mark Keep private.",
                    "Your password. It unlocks your copy of the family's keys on your device. It is never sent to the server.",
                    "Your recovery phrase. It unlocks a second copy of the keys, and it restores an encrypted backup.",
                    "The technical names. Your password is checked with OPAQUE, and keys are sealed with X-Wing, which is designed to hold up against quantum computers.",
                ]
            ),
            .Heading("What this means for you"),
            .Para(
                "When something needs to read your data — to show it to you, run an export, or build a report — your app sends the key with that request. The server uses it for that one task, writes an audit entry, then drops it. This is not end-to-end encryption: the server can read your data while it holds your key. A family created on an older self-hosted server may still use a key that server holds. You can review those accesses in the activity log."
            ),
            .Callout(
                .WARNING,
                "Your password unlocks your keys, so a forgotten password needs another way to reach them: another signed-in device, your recovery phrase, or the 72-hour recovery service where it is available. A reset started by email waits 72 hours and you can cancel it. Keep your recovery phrase safe."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "data-tiers",
        category: "privacy-security",
        title: "What is encrypted (data tiers)",
        summary: "Operational metadata stays readable; medical details are encrypted; private items are excluded from automated processing.",
        keywords: [
            "tiers", "tier 0", "tier 1", "tier 2", "metadata", "encrypted",
            "exclude from processing", "private",
        ],
        body: [
            .Para(
                "Not everything needs the same protection, so DossierMD sorts data into three tiers. This lets " +
                    "the app stay fast and useful while keeping the sensitive parts encrypted."
            ),
            .Heading("The three tiers"),
            .Bullets(
                [
                    "Tier 0 — operational metadata. Details such as a record's type, the date, and which person it belongs to. These stay readable so lists, filters and calendars work without unwrapping a key.",
                    "Tier 1 — medical content. The substance — condition and medication names, notes, lab values, people's names, document files and file names. This is always encrypted under your family's keys and only decrypted through an audited path.",
                    REGIMEN_PRIVACY_COPY + " " + "Tier 2 — private. Items you mark \"exclude from processing\". These are encrypted like Tier 1 (with a separate private key when your family's keys are held on your devices), and no background agent ever reads, indexes or includes them — they're skipped by search indexing, exports to other people, and reports.",
                ]
            ),
            .Callout(
                .TIP,
                "Have a record you want kept out of any automated handling? Turn on exclude from processing on " +
                    "that record to make it Tier 2. It still shows to you; it just stays invisible to every agent."
            ),
            .Para(
                "A document list can show dates and types without a key, while file names and the files themselves stay encrypted until you open them."
            ),
        ]
    ),
    HelpArticle(
        slug: "data-regions",
        category: "privacy-security",
        title: "Where your data lives",
        summary: "Your data is stored and processed by the DossierMD server you sign in to, and that server's operator decides where it runs.",
        keywords: [
            "region", "data residency", "hosting", "servers", "storage", "where", "third party", "location", "self-hosted", "operator", "GDPR",
        ],
        body: [
            .Para(
                "Your family's data is stored and processed by the DossierMD server you sign in to. Whoever runs that " +
                    "server (you, if you host it yourself) decides where it runs, and so which country your data lives in."
            ),
            .Heading("One server holds everything"),
            .Bullets(
                [
                    "Storage. Your database records, uploaded documents and photos, and backups are kept by that server. Sensitive health details are encrypted at rest under your family key.",
                    "Keys. Each server has its own, separate encryption keys. Your family's keys never exist on another DossierMD server.",
                    "Processing. Everything that reads or works on your data — search, reports, document text extraction, reminders, AI features — runs on that server, unless its operator sets up an outside service.",
                    "Accounts. An account belongs to one server and is never replicated. Nothing is automatically copied to another server.",
                ]
            ),
            .Heading("Processing and external services"),
            .Para("Some features have specific external-service considerations:"),
            .Bullets(
                [
                    "Document scans are OCR'd and lab values extracted by software running on the server itself.",
                    "Search indexing and the assistant run on the server. The operator's configuration determines which AI services are used. External photo estimation requires your explicit consent.",
                    "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection.",
                    "Food databases, medical code sets (ICD-10 / SNOMED) and supplement catalogs use self-hosted copies — a barcode scan or diagnosis lookup is answered locally, never by calling an external service.",
                    "Your workout route is decrypted and drawn on your own device. The map behind it is the one exception we name: on iPhone that background comes from Apple Maps, so Apple sees the rough area to draw — never the route itself.",
                ]
            ),
            .Callout(
                .NOTE,
                "Connecting an integration (say Withings or Oura) pulls readings from that provider into your server, " +
                    "and a share link you create lets its recipient view exactly what you shared. Emails the server sends carry links, not your records."
            ),
            .Heading("Moving to another server"),
            .Para(
                "Servers are independent, so there's no automatic move. You can export a portable " +
                    "archive of your data from the Your data page at any time to keep your own copy. To move an " +
                    "existing account to another server, ask the operators of both servers."
            ),
            .Action("Open Your data", HelpRoutes.YOUR_DATA, outline: true),
        ]
    ),
    HelpArticle(
        slug: "audit-log",
        category: "privacy-security",
        title: "The activity log",
        summary: "Every privileged action — decryption, exports, shares — is recorded, and you can review it in Settings.",
        keywords: ["audit", "activity log", "history", "access", "decryption", "exports", "transparency"],
        body: [
            .Para(
                "Because decryption is meant to be rare and intentional, DossierMD records it. The activity log " +
                    "is an append-only record of every privileged action taken on your family's data — so nothing " +
                    "happens to your records silently."
            ),
            .Heading("What shows up"),
            .Bullets(
                [
                    "Each time your family's key is used to read encrypted data.",
                    "Records, documents, measurements, labs and events being created, edited or deleted.",
                    "Exports, backups, and physician share or report links being created, viewed or revoked.",
                    "People and relationships changing, and connections or sharing with other families.",
                ]
            ),
            .Para(
                "Each entry shows who acted — you, another member, someone from a connected family, or a background " +
                    "worker (like the search indexer) — plus the action and when it happened. Background jobs run under " +
                    "their own identity, so automated access is just as visible as your own."
            ),
            .Para(
                "When someone from a connected family acts here, such as asking for an emergency report, the entry " +
                    "starts with “Connected family” and that family's name. After the two families disconnect, it says " +
                    "“Another family”."
            ),
            .Steps(
                [
                    "Open Settings.",
                    "Find the Activity log card.",
                    "Scroll the newest-first list and use Load more to go back further.",
                ]
            ),
            .Callout(
                .NOTE,
                "Reading the log itself isn't logged (that would be endless), but it captures the actions that " +
                    "matter. The log is append-only — entries can't be edited or removed."
            ),
            .Action("Open the activity log", HelpRoutes.SETTINGS),
        ]
    ),
    HelpArticle(
        slug: "recovery-and-access",
        category: "privacy-security",
        title: "Recovery phrase and account access",
        summary: "How your recovery phrase, password and sign-in fit together to protect your encrypted data.",
        keywords: [
            "recovery", "password", "access", "sign in", "forgot password",
            "change password", "lockout",
        ],
        body: [
            .Para(
                "Two separate things control access to your data: your password (how you sign in day to day) and your " +
                    "recovery phrase (a separate way to recover your family's encryption key)."
            ),
            .Heading("Your recovery phrase"),
            .Para(
                "Shown once at sign-up, the 24-word phrase is a second way to unlock your family key — independent of " +
                    "your password and of the server. It's never stored in a form we can read back. Family owners can use " +
                    "an eligible phrase for account recovery on the web if they lose access to both their password and " +
                    "email. A phrase issued to another person cannot recover the owner's login. Keep it somewhere safe " +
                    "and private — see saving your recovery phrase."
            ),
            .Heading("Your password"),
            .Bullets(
                [
                    "Use a strong, unique password (at least 12 characters).",
                    "Changing your password signs out your other sessions — existing logins stop working, so a leaked session can't linger.",
                    "Where your family's keys are held on your devices, your password also unlocks your copy of them. That is what makes the recovery phrase essential.",
                ]
            ),
            .Callout(
                .WARNING,
                "Forgot your password? Use the email reset link while you still have access to your email. If your " +
                    "account uses a passkey and no authenticator app, the reset waits 72 hours. If you " +
                    "also lose email access and own the family, use your eligible recovery phrase on the web. If you own a family and nobody else can open its records, the reset may also need your recovery phrase, so keep it safe."
            ),
            .Para(
                "After an email reset or recovery with your phrase, sign in with your new password. " +
                    "If two-factor authentication is on, you still need your authenticator or an unused two-factor recovery code."
            ),
            .Heading("If you use a passkey and no authenticator app"),
            .Para("Signing in with your password also needs your passkey, so a stolen password isn't enough. If this device can't use passkeys, sign in on one that can, or reset your password."),
            .Para("A password reset waits 72 hours before it takes effect. We email you, and Settings → Security shows a notice with a Cancel reset button. To cancel, enter your current password or use a passkey you added before the reset was asked for. Your current password and passkeys keep working until then. When the reset takes effect, every device is signed out and your passkeys are removed."),
            .Para("Didn't ask for a reset? Use the link in the email, or Cancel reset. Recovery with your recovery phrase doesn't wait."),
            // Copy twin: shared/src/help/content/privacy-security.tsx "If you've lost your recovery phrase".
            .Heading("If you've lost your recovery phrase"),
            .Para("If you own a family and nobody else can open its records, a password reset normally needs your recovery phrase. Without it, you may be able to use the 72-hour recovery, if the server runs it and it is switched on for your family."),
            .Steps(
                [
                    "Ask for a reset link, and open it on the device you will finish on. If it opens in the browser and you want to use the app, copy the link and paste it on the app's sign-in screen.",
                    "Enter your email and a new password, then choose I don't have my recovery phrase and Start the 72-hour recovery. The password that counts is the one you set when you finish.",
                    "Wait 72 hours. Keep the same browser or app: clearing its data, closing a private window or removing the app can lose the request on that device.",
                    "Open the recovery again (the sign-in page links to it) and set your new password.",
                ]
            ),
            .Para("We email a notice with a cancel link. Anyone who opens that link, or who signs in to the account and chooses Cancel recovery in Settings → Security, stops the request. Changing the password or the sign-in email also ends it. Until you finish, your current password and passkeys keep working. When you finish, every device is signed out and your passkeys are removed. Private items and sealed journal entries can't be recovered this way."),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    // Copy twin: shared/src/help/content/privacy-security.tsx ↔ Android ui/help/HelpContent.kt.
    HelpArticle(
        slug: "account-security",
        category: "privacy-security",
        title: "Keep your account secure",
        summary: "Add a second way to prove it's you, check your recent activity, and use the link in our security emails if something looks wrong.",
        keywords: ["security", "passkey", "authenticator", "two-factor", "second factor", "recent activity", "sign-in history", "this wasn't me", "new device", "stolen password", "hacked"],
        body: [
            .Heading("Add a passkey or authenticator app"),
            .Para("A password can be stolen. Add a passkey or an authenticator app in Settings → Security so a stolen password isn't enough. Until you do, the app shows a Protect your health records card. Choose Set up to add one, or Not now to hide the card."),
            .Heading("Recent activity"),
            .Para("Settings → Security lists your recent sign-ins, failed sign-in attempts and changes to your password, email, passkeys and API keys. Each entry shows the time, the device or browser and the network address. Nobody else in your family can see this list."),
            .Para("Don't recognise something? Change your password and sign out any device you don't know."),
            .Heading("The \"this wasn't me\" link"),
            .Para("We email you when someone signs in on a new device, when your sign-in email changes, and when a password reset is waiting. Each email has a link to use if it wasn't you. The link works once, for 72 hours, and opens in your browser. Nothing changes until you press Secure my account."),
            .Bullets(
                [
                    "New device or changed email: everyone is signed out, your API keys are revoked and your current password stops working. If your sign-in email changed after we sent the link, it goes back to the address we sent it to. A passkey or authenticator app added since that email was sent is removed; if one is, a password reset then waits 72 hours. Share links, invitations and emergency access set up from your account since then are ended. Your recovery phrase stops working, so make a new one in Settings → Security. Then we email you a link to set a new password.",
                    "Waiting password reset: the reset is cancelled. Nothing else changes.",
                ]
            ),
            .Heading("New devices wait an hour"),
            .Para("For the first hour after signing in on a new device, some changes aren't available: changing your email, setting up or turning off an authenticator app, getting new two-factor recovery codes, adding or removing a passkey, creating an API key and replacing your recovery phrase. This gives you time to act on the new-device email. You can still change your password."),
            .Para("A device counts as new again after it has been signed out."),
            .Heading("Confirming it's you before sharing"),
            .Para("Before you create a share link, invite someone or connect with another family, you may be asked to confirm it's you with your password or a passkey. After that you won't be asked again for a few minutes."),
            .Action("Open Settings", HelpRoutes.SETTINGS),
        ]
    ),
    HelpArticle(
        slug: "duress-pin",
        category: "privacy-security",
        title: "Duress PIN",
        summary: "Opens an empty app instead of refusing to unlock.",
        keywords: [
            "duress", "coercion", "decoy", "app lock", "PIN", "safety", "empty", "hidden",
        ],
        body: [
            .Para(
                "If you use a PIN app lock, you can also set a second, separate PIN — a duress PIN. " +
                    "Typing it at the unlock screen opens the app in an empty, signed-out-looking state " +
                    "instead of your real data, rather than refusing to unlock or showing an error."
            ),
            .Heading("Why it opens empty rather than refusing"),
            .Para(
                "A wrong-PIN message, or a lock that simply won't open, tells whoever is watching that " +
                    "there's something being protected. Opening a plausible, empty app doesn't. Your real " +
                    "data is never touched by this — it stays exactly as it was, still locked behind your " +
                    "real PIN."
            ),
            .Heading("Setting it up"),
            .Para(
                "In Settings → Security → App lock, turn on PIN app lock. The setup dialog has an " +
                    "optional \"Duress PIN\" field alongside your real one — it must be a different " +
                    "number. Leave it blank and there is no duress PIN to use."
            ),
            .Heading("Widgets can give it away"),
            .Para(
                "Home screen widgets keep showing your last values while DossierMD is locked, and go " +
                    "blank when you enter the duress PIN. Someone watching could tell that the empty app " +
                    "is a decoy. To avoid that, remove the DossierMD widgets from your phone."
            ),
            .Callout(
                .NOTE,
                "The PIN unlock screen never mentions a duress PIN — it asks for a PIN and nothing " +
                    "else, whichever one you enter."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    // Three-way twin: shared/src/help/content/privacy-security.tsx ↔ Android ui/help/HelpContent.kt.
    HelpArticle(
        slug: "deleting-your-data",
        category: "privacy-security",
        title: "Deleting your data",
        summary: "Delete a family, leave with a choice of what stays, or close your login; understand the limits and backup window.",
        keywords: ["delete", "erasure", "leave", "close account", "retention", "backup", "privacy"],
        body: [
            .Para(
                "Download an export or portable archive from Your data before deleting anything you want " +
                    "to keep."
            ),
            .Heading("Delete a family"),
            .Para(
                "On Your data, the family's owner can choose Delete to erase the whole family. Confirm " +
                    "with DELETE, your password and your two-factor code if enabled. This cannot be undone."
            ),
            .Para(
                "While a family is being deleted, access ends immediately and the status shows " +
                    "\"Deleting…\". It changes to \"Deleted\" when deletion has completed."
            ),
            .Heading("Leave a family"),
            .Para(
                "Open Settings → Families, or your own profile menu, to leave a family shared with other " +
                    "logins. You decide what stays; you do not need an owner's permission."
            ),
            .Bullets(
                [
                    "Everything stays with the family — your record becomes a managed record for the family.",
                    "Only my name stays — your name, photo, relationships, relationship label, sex, birth year and deceased status remain. Your exact date of birth, blood type and date of death are cleared; other health data is deleted.",
                    "My name and hereditary conditions stay — the same basic profile and records marked hereditary remain; attached documents and other health data are deleted.",
                    "Nothing stays — remove me completely — your person record, relationships, links and health data are deleted from this family.",
                ]
            ),
            .Para(
                "You can also take a copy into a new personal family before removal. Save its recovery " +
                    "phrase when it is shown: you see it once."
            ),
            .Para(
                "If you are the last owner, choose a new owner. If you are the only login, use Delete this family in Your data instead. Confirm with your password and two-factor code if enabled. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured. They cannot veto your choice."
            ),
            .Heading("Close your account"),
            .Para(
                "The close-account dialog in Settings previews the families that will be erased and lets you choose what stays in each shared family, with a new owner where needed. Families only you used are erased. Your login ends immediately and is deleted after the requested deletions finish, normally within minutes. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice."
            ),
            .Para(
                "Your account is closed. Deletion finishes within minutes."
            ),
            .Para(
                "Operator erasures and older app versions default to Everything stays with the family in shared families; if you were the only owner, a remaining member is automatically promoted. A completion email is attempted only when email delivery is configured; deletion does not wait for the email."
            ),
            .Heading("While a person is being removed"),
            .Para(
                "Their profile disappears from the member list immediately. During the pending window, " +
                    "family-wide lists and individual records may still show their data until the deletion " +
                    "sweep finishes."
            ),
            .Heading("What deletion cannot reach"),
            .Para(
                "Copies you downloaded, and emails already sent, aren't affected."
            ),
            .Para(
                "Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login."
            ),
            .Heading("Backups"),
            .Para(
                "Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself."
            ),
            .Action("Open Your data", HelpRoutes.YOUR_DATA, outline: true),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
]

// --- Backup & export ---------------------------------------------------------
// Twins: shared/src/help/content/backup-export.tsx ↔ Android ui/help/HelpContent.kt.

private let backupExport: [HelpArticle] = [
    HelpArticle(
        slug: "portable-archive",
        category: "backup-export",
        title: "Download a portable archive",
        summary: "Download a readable ZIP with your records, files and an offline viewer.",
        keywords: [
            "archive", "zip", "portable", "gdpr", "longevity", "download",
            "your data", "offline viewer", "fhir",
        ],
        body: [
            .Para(
                "The portable archive is a readable copy of your family's records and files. " +
                    "Archive contents depend on your current access. Health-history questionnaires and private journals are included only when you can access them. " +
                    "Use it to keep a long-term copy or move your data to another " +
                    "system. Find it on the Your data page (in the Data menu)."
            ),
            .Steps(
                [
                    "Go to the Your data page (in the Data menu).",
                    "Choose Download my archive.",
                    "Save the file somewhere safe — a personal drive, a backup disk, or cloud storage you trust.",
                ]
            ),
            .Heading("What's inside"),
            .Para("The ZIP is decrypted and human-readable, and contains:"),
            .Bullets(
                [
                    "A self-contained offline viewer (index.html) — open it by double-clicking it in a browser, without a server or internet connection. It provides read-only pages and charts for the archived data, explains any viewing limitations, and respects the features you've hidden, with a control to reveal them.",
                    "Structured JSON — one file per resource (people, relationships, records, measurements, events, documents, lab panels, supplements).",
                    "Your raw uploaded files in their original format, plus profile photos and any meal photos you took.",
                    "A FHIR bundle for moving into other health software.",
                ]
            ),
            .Callout(
                .TIP,
                "The archive is decrypted and includes records marked private or excluded from processing. Private " +
                    "journals are included only when you have access to them. Store the ZIP somewhere only authorised " +
                    "people can reach."
            ),
            .Para("In a family that holds its own keys, only your device can read the words of your journal. DossierMD adds them to your archive on your device, after the download. Another person's archive never contains them. If this device cannot open some entries, the app tells you."),
            .Para("An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered."),
            .Para("The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file."),
            .Para("Your server's operator may enable archive upload after the required security checks. It appears only when available to your account."),
            .Para("Archive merge is additive and is not encrypted-backup restore."),
            .Action("Open Your data", HelpRoutes.YOUR_DATA),
        ]
    ),
    HelpArticle(
        slug: "export-import",
        category: "backup-export",
        title: "Export your data",
        summary: "Get a readable JSON or FHIR copy of your data.",
        keywords: ["export", "json", "fhir", "readable", "transfer", "your data"],
        body: [
            .Para("Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI."),
            .Heading("Advanced — JSON and FHIR"),
            .Para("JSON includes people, relationships, medical records and document metadata, without original file bytes."),
            .Para("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes."),
            .Para("A note's DocumentReference is a mapped medical record, not an uploaded document's metadata or file. Neither feed promises all modern measurements, regimen, nutrition, workout or journal domains. FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR, and carries no conformance guarantee."),
            .Para("API: GET /families/{id}/export?fmt=json|fhir"),
            .Para("CLI: dossiermd export --family <id> --format json or dossiermd export --family <id> --format fhir."),
            .Para("Interactive HTTP API callers need X-Step-Up-Token from recent identity confirmation. The CLI is an operator route and does not need a browser receipt. Every readable export is audited."),
            .Action("Open Your data", HelpRoutes.YOUR_DATA),
        ]
    ),
    HelpArticle(
        slug: "backup-restore",
        category: "backup-export",
        title: "Encrypted backup and restore",
        summary: "Keep sensitive fields encrypted in a disaster-recovery backup, restored with its matching recovery phrase.",
        keywords: [
            "backup", "restore", "encrypted", "ciphertext", "recovery phrase",
            "disaster recovery", "cli",
        ],
        body: [
            .Para(
                "An encrypted backup restores a family's records after a server loss or rebuild. Sensitive fields " +
                    "stay encrypted during backup; operational metadata is included in readable form. Family backups do " +
                    "not include login accounts."
            ),
            .Para("An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts."),
            .Para("You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself."),
            .Heading("How restore works"),
            .Para(
                "To restore, you supply the recovery phrase that matches the backup. The phrase unlocks a recovery " +
                    "copy of your family's encryption key and protects it under the new instance's key, so the original " +
                    "server key is never needed. Record ids are preserved during restore, which is what keeps the " +
                    "encrypted fields readable."
            ),
            .Callout(
                .WARNING,
                "An encrypted backup cannot be restored without its matching recovery phrase."
            ),
            .Heading("Choose a backup or export format"),
            .Bullets(
                [
                    "Encrypted backup — same-version disaster recovery; stays encrypted; needs the recovery phrase to restore.",
                    "Portable archive — best for moving across versions and keeping a readable long-term copy.",
                    "Export — a readable JSON/FHIR feed for other tools.",
                ]
            ),
            .Para(
                "Choose Download encrypted backup on Your data. Operators can also use the dossiermd backup and restore " +
                    "commands to manage recovery and scheduled backups."
            ),
            .Para("For instructions, open Support if it is available on your instance. Do not send recovery phrases, archive passphrases or medical files in a support ticket."),
            .Action("Open Support", HelpRoutes.SUPPORT, outline: true),
            .Action("Open Your data", HelpRoutes.YOUR_DATA),
        ]
    ),
]

// --- Integrations ------------------------------------------------------------

private let integrations: [HelpArticle] = [
    HelpArticle(
        slug: "integrations-overview",
        category: "integrations",
        title: "Integrations: what is supported where",
        summary: "Compare common import, sync and viewing capabilities across the web, Android and iOS apps.",
        keywords: [
            "integrations", "supported", "matrix", "comparison", "platforms",
            "web", "android", "ios", "import", "sync",
        ],
        body: [
            .Para(
                "DossierMD can import health data from files and connected devices. File imports are parsed on your " +
                    "DossierMD server, food lookups use its local catalog, and the phone apps read Apple Health or Health " +
                    "Connect on your device. Availability also depends on the features enabled for your account."
            ),
            .Matrix(
                [
                    MatrixRow("Measurement file import (generic CSV)", .YES, .YES, .YES, "Upload a readings file into a person's measurements."),
                    MatrixRow("Health data import (7 platform export formats)", .YES, .YES, .YES, "Apple Health, Google Fit, Fitbit, Garmin, Dexcom, LibreView and generic CSV export files. Parsed on your own server; no credentials needed."),
                    MatrixRow("LibreView (FreeStyle Libre CGM)", .PARTIAL, .YES, .YES, "Android and iOS pull readings on-device and protect the LibreView password in the device Keystore or Keychain. Android can sync in the background; iOS syncs while the app is open. Web supports LibreView history-file imports."),
                    MatrixRow("Barcode scanning (food)", .PARTIAL, .YES, .YES, "Both phone apps support camera scanning; on web, scan or enter the code."),
                    MatrixRow("Open Food Facts / USDA food databases", .YES, .YES, .YES, "Operators import the catalog; all apps search it without external lookup requests."),
                    MatrixRow("ICD-10 / SNOMED code sets", .YES, .YES, .YES, "Operator-run admin import; powers coded-condition search."),
                    MatrixRow("Apple Health / Health Connect (on-device sync)", .NO, .YES, .YES, "The phone reads the hub on-device and sends only readings — no credentials."),
                    MatrixRow("Device / wearable batch sync (API)", .NO, .YES, .YES, "The phone apps push Health Connect / HealthKit readings over this endpoint."),
                    MatrixRow("DICOM imaging viewer", .YES, .PARTIAL, .PARTIAL, "All apps render supported slices in-app. Web also has an advanced Cornerstone viewer; native apps offer download for unsupported formats."),
                    MatrixRow("Physician share / report links", .YES, .YES, .YES, "Time-boxed links for documents and a person's profile report."),
                ]
            ),
            .Para(
                "Want to bring readings in now? See \"Import health data (CSV and devices)\". To learn how food " +
                    "search and barcodes work, read \"Food databases\"."
            ),
            .Action("Open integrations", HelpRoutes.INTEGRATIONS),
        ]
    ),
    HelpArticle(
        slug: "import-measurements",
        category: "integrations",
        title: "Import health data (CSV and devices)",
        summary: "Import a CSV or platform export, review the readings before saving, and keep track of their source.",
        keywords: [
            "import", "csv", "measurements", "readings", "apple health", "google fit",
            "libreview", "batch", "health data source", "device",
        ],
        body: [
            .Para(
                "You can import a file of readings into a person's measurements, including history from a glucose " +
                    "meter, a scale's app, or a platform export. The file is parsed on your DossierMD server, and " +
                    "sensitive reading values are encrypted when stored."
            ),
            .Heading("Import a CSV or export file"),
            .Para("Open the Import data page (in the Data menu) and drop your export onto the page, or choose it from your files."),
            .Steps(
                [
                    "Drop the file on the page — or, on a phone, tap \"Choose a health export\".",
                    "DossierMD reads it and shows you a preview before anything is saved: how many readings are new, how many you already have, how many it could not read, the dates they cover, and each metric's value range and unit — so a pounds-for-kilograms mis-read is visible before you commit to it.",
                    "Check the person the readings belong to, then press the import button. It names the exact number it is about to save.",
                    "Re-importing is safe. Readings you already have are skipped, not duplicated, so you can re-run a file after fixing a few rows in it.",
                ]
            ),
            .Para(
                "Seven export formats are recognised: Apple Health (export.zip), Google Fit (Takeout), Fitbit " +
                    "(Takeout), Garmin Connect (a per-metric CSV), Dexcom Clarity, LibreView glucose history, and a " +
                    "generic CSV — which needs a metric column, a value column, and a date or timestamp column; " +
                    "units and notes are optional, and blood pressure can be written as \"120/80\"."
            ),
            .Callout(
                .TIP,
                "Unknown metric names become custom metrics named after the column, so nothing is dropped just " +
                    "because it does not match a built-in type."
            ),
            .Heading("Where a health data source comes from"),
            .Para(
                "You do not register sources by hand. The first time you import a file for a person, DossierMD " +
                    "creates a health data source for that person and that format — \"Apple Health · file import\", say — " +
                    "and stamps every reading from the file with it. Import that format again and the readings join the " +
                    "same source, so its reading count and last-import date stay up to date. Sources created for you this " +
                    "way appear under Where your readings come from on the Import data page, alongside any phone or " +
                    "wearable that syncs."
            ),
            .Heading("The batch endpoint and the phone apps"),
            .Para(
                "The Android and iOS apps can also send readings from Health Connect and Apple Health directly to " +
                    "DossierMD. File imports provide another way to add history or data your phone cannot access. See " +
                    "Apple Health and Health Connect for how that live path works."
            ),
            .Action("Open Import data", HelpRoutes.IMPORT_DATA),
            .Action("View integrations", HelpRoutes.INTEGRATIONS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "food-databases",
        category: "integrations",
        title: "Food databases (Open Food Facts, USDA)",
        summary: "Food search and barcode lookups use the catalog on your DossierMD server.",
        keywords: [
            "food", "nutrition", "open food facts", "off", "usda", "fooddata central",
            "catalog", "barcode", "search", "database",
        ],
        body: [
            .Para(
                "When you log food, the search box looks up products in a local food catalog that lives on your " +
                    "own server. Out of the box it ships a small set of common foods, and an operator can grow it to " +
                    "millions of items by bulk-importing public databases."
            ),
            .Heading("Where the data comes from"),
            .Para(
                "The two supported sources are Open Food Facts (community product data, including packaged goods and " +
                    "barcodes) and USDA FoodData Central (detailed nutrient data). An operator or admin downloads a dump " +
                    "and imports it once; from then on it is part of your catalog. Both sources normalise to a per-100g " +
                    "serving, and your client scales it by how much you actually ate."
            ),
            .Callout(
                .NOTE,
                "Importing is an operator task, run from the Admin panel or the command line. Everyday users " +
                    "just search a catalog that is already populated."
            ),
            .Heading("Search and barcode privacy"),
            .Para(
                "Searching for a food and scanning a barcode both read your local database. There is no per-lookup " +
                    "call to any external service, so what you search or scan is not sent to a food-data provider. A " +
                    "scanned barcode resolves against the same local catalog the search uses."
            ),
            .Para(
                "On iPhone and Android the camera scans barcodes directly; on the web you can scan on supported " +
                    "browsers or type the code in. Either way the result prefills a food so you can adjust the amount and save."
            ),
            .Action("Open nutrition", HelpRoutes.NUTRITION),
        ]
    ),
    HelpArticle(
        slug: "health-connect",
        category: "integrations",
        title: "Apple Health and Health Connect",
        summary: "Sync readings from your phone's health store, with permissions you control.",
        keywords: [
            "apple health", "healthkit", "health connect", "google fit", "wearable",
            "steps", "vitals", "on-device", "companion", "sync",
        ],
        body: [
            .Callout(
                .NOTE,
                "On-device sync is implemented in the Android and iOS apps. The web app supports file imports from " +
                    "these platforms; see Import health data (CSV and devices)."
            ),
            .Para(
                "Apple Health (HealthKit) and Android's Health Connect are the hubs where your phone collects steps, " +
                    "heart rate, weight, sleep and more from apps and wearables. The DossierMD phone apps read the types " +
                    "you authorise and send them to your DossierMD record. Android supports background sync; iOS syncs " +
                    "when you open the app or choose Sync now."
            ),
            .Heading("The privacy model"),
            .Para(
                "The app reads Health Connect or HealthKit on the phone itself and pushes only the resulting readings " +
                    "to your own backend over the batch endpoint. There is no server-side cloud pull of your health " +
                    "platform: the server never holds Apple or Google credentials and never reaches out to those accounts " +
                    "on its own."
            ),
            .Para(
                "Readings travel to DossierMD over an encrypted connection. The server then encrypts sensitive values " +
                    "under your family's key before storing them. Your phone's health-store permissions control which " +
                    "types DossierMD can read."
            ),
            .Heading("Bringing older history in"),
            .Para(
                "The first phone sync requests up to a year of available history, subject to the platform's " +
                    "permissions and the data in your health store. For older history, most platforms can export a file. " +
                    "Apple Health produces an export.zip, Google Fit exports through Takeout, and many devices export " +
                    "CSVs. Drop any of those on the Import data page and the readings flow straight into the right " +
                    "person."
            ),
            .Action("View integrations", HelpRoutes.INTEGRATIONS),
            .Action("Import a file instead", HelpRoutes.IMPORT_DATA, outline: true),
        ]
    ),
]

// --- Settings & account ------------------------------------------------------

private let settingsAccount: [HelpArticle] = [
    HelpArticle(
        slug: "units-and-coding",
        category: "settings-account",
        title: "Units and medical coding",
        summary: "Set your theme, the medical code system used for conditions, and the units used for food.",
        keywords: [
            "theme", "dark mode", "light mode", "ICD-10", "SNOMED", "taxonomy",
            "metric", "imperial", "grams", "ounces", "appearance",
        ],
        body: [
            .Para(
                "A few preferences in Settings shape how DossierMD looks and how it stores the things you record."
            ),
            .Heading("Appearance"),
            .Para(
                "Under Appearance you can switch between Light, Dark, and System themes. System follows whatever " +
                    "your device is set to, so the app flips automatically at sunset if you have that enabled."
            ),
            .Heading("Medical coding (taxonomy)"),
            .Para(
                "When you pick a condition or allergy from the suggestion list, DossierMD can attach a standard code " +
                    "so your records line up with a recognised vocabulary. Choose ICD-10, SNOMED CT, or none. Free text " +
                    "remains available with any setting; adding a code is optional."
            ),
            .Callout(
                .NOTE,
                "This only applies to new records you save going forward. Existing records keep the code they " +
                    "were saved with; switching does not re-map them."
            ),
            .Heading("Food units"),
            .Para(
                "The Food and nutrition units setting (Metric grams and millilitres, or Imperial ounces and " +
                    "fluid ounces) controls only how serving sizes are shown and entered in Nutrition. It is separate " +
                    "from your body units (height and weight), which stay on your device. Calories are always kcal and " +
                    "macros are always grams."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS),
        ]
    ),
    HelpArticle(
        slug: "members-and-seats",
        category: "settings-account",
        title: "Members, logins and invites",
        summary: "Invite people to sign in to your family, understand managed people versus logins, and read your limits.",
        keywords: [
            "invite", "login", "user", "member", "managed", "seat",
            "quota", "storage", "role", "owner", "admin",
        ],
        body: [
            .Para(
                "There are two kinds of people in a family. A managed person is someone you track but who has no " +
                    "login — a child, a parent, a relative whose history you record. A login member is someone with " +
                    "their own account who can sign in and see the family."
            ),
            .Heading("Invite someone to sign in"),
            .Steps(
                [
                    "Open Users and choose Invite user (only owners and admins can do this).",
                    "Enter their email and pick a role. They get an emailed link to accept; the link is also shown so you can copy it yourself.",
                    "If they are already a managed person in your tree, the invite can let them claim that exact person on accept — so all the history you already recorded for them stays attached.",
                ]
            ),
            .Para("You may be asked to confirm it's you first, with your password or a passkey."),
            .Para("They'll need a code sent to the invited email address before they can accept."),
            .Para("Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting."),
            .Callout(.NOTE, "One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family."),
            .Para("A handover invitation creates their account and moves their record after they confirm the code sent to the invited email address and finish setting up their account."),
            .Para("Owner and Admin invitations start with view-only access. An owner must confirm the invited role in Users before the person can make changes. If asked to verify their email address, they need to do that first. Declining the role leaves view-only access. Can edit and View only invitations take effect when accepted."),
            .Heading("Seats and storage"),
            .Para("Each family has limits on tracked people, login users and total storage. Plan & limits shows your current usage and allowances, including any operator-set limits. Backup and export remain available on every plan and when billing is off."),
            .Para("Plan & limits shows whether billing is available for your account. Where it is not, your server's operator sets the limits."),
            .Para(
                "Removing a login does not delete their records — that person simply becomes managed again and " +
                    "can be re-invited later."
            ),
            .Action("Plan & limits", HelpRoutes.PLAN),
            .Action("Manage users", HelpRoutes.USERS),
            .Action("Add a person", HelpRoutes.PEOPLE, outline: true),
        ]
    ),
    HelpArticle(
        slug: "profile-photos",
        category: "settings-account",
        title: "Profile photos and avatars",
        summary: "Upload an encrypted profile photo, or use the generated initials avatar.",
        keywords: ["photo", "avatar", "picture", "initials", "encrypted", "profile", "image"],
        body: [
            .Para(
                "Every person can have a profile photo. It is treated like the rest of your health data: the " +
                    "image itself is encrypted at rest under your family key, and only a tiny flag (that a photo " +
                    "exists) is stored in the clear so the app can show an avatar without unlocking anything."
            ),
            .Heading("Add or change a photo"),
            .Steps(
                [
                    "Open People and tap the person to open their page.",
                    "Use the avatar at the top of their profile to upload an image.",
                    "The new photo appears immediately, everywhere that person is shown — the people list, both tree views, their page, and the account menu.",
                ]
            ),
            .Heading("The generated avatar"),
            .Para(
                "Until you upload a photo, DossierMD draws a friendly placeholder: the person's initials on a " +
                    "soft gradient. The colour is derived from their name, so the same person looks identical on every " +
                    "screen and even across the web, iOS and Android apps."
            ),
            .Callout(
                .TIP,
                "A profile photo is optional. If you prefer not to upload one, the initials avatar remains available."
            ),
            .Action("Open People", HelpRoutes.PEOPLE),
        ]
    ),
    // Three-way twin: shared/src/help/content/settings-account.tsx ↔ Android ui/help/HelpContent.kt.
    HelpArticle(
        slug: "change-email",
        category: "settings-account",
        title: "Verify or change your email",
        summary: "Check your email verification status and confirm a new sign-in address.",
        keywords: ["email", "verify", "verified", "unverified", "change email", "sign in", "code"],
        body: [
            .Para("Open Settings → Security to verify or change your sign-in email."),
            .Heading("Verify your email"),
            .Para(
                "Verified means you have confirmed your email address. Unverified means you still need to " +
                    "confirm it."
            ),
            .Para("If your email shows Unverified, tap Verify and enter the code we send."),
            .Para("Accounts created through an invitation are verified when you confirm the invitation code."),
            .Heading("Changing your email"),
            .Para("Choose Change email and enter the new address and your current password."),
            .Para(
                "We email a code to the new address if the address can be used. Your sign-in email changes " +
                    "only once you enter it (or open the link). After that you sign in again with the new address, " +
                    "and we let the old address know."
            ),
            .Para("To stop a change you haven't confirmed yet, choose Cancel change. The code and link then stop working."),
            .Para("We also send the old address a link that undoes the change for 72 hours."),
            .Para("If you signed in on a new device, you can change your email one hour after that."),
            .Action("Open Settings", HelpRoutes.SETTINGS),
        ]
    ),
    HelpArticle(
        slug: "close-account",
        category: "settings-account",
        title: "Close your account",
        summary: "Review the families that will be erased and choose what stays in each shared family before your login is deleted.",
        keywords: [
            "close", "delete account", "erasure", "shared",
            "retention", "preview", "leave", "sign out forever",
        ],
        body: [
            .Para(
                "You can close your account from the bottom of Settings. Closing ends your login immediately. " +
                    "When closure completes, your login and credentials are deleted."
            ),
            .Callout(
                .WARNING,
                "Closing an account cannot be undone. Download an export or portable archive from Your data " +
                    "before closing if you want to keep a copy."
            ),
            .Heading("Review before closing"),
            .Para(
                "Before you confirm, the dialog shows a preview of the families that will be erased and the families shared with other logins. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice."
            ),
            .Para(
                "Families where you are the only login are erased. For each family shared with other logins, " +
                    "choose what stays:"
            ),
            .Bullets(
                [
                    "Everything stays with the family — your record becomes a managed record for the family.",
                    "Only my name stays — your name, photo, relationships, relationship label, sex, birth year and deceased status remain. Your exact date of birth, blood type and date of death are cleared; other health data is deleted.",
                    "My name and hereditary conditions stay — the same basic profile and records marked hereditary remain; attached documents and other health data are deleted.",
                    "Nothing stays — remove me completely — your person record, relationships, links and health data are deleted from this family.",
                ]
            ),
            .Para(
                "If you are the last owner of a shared family, use its new-owner picker to choose a remaining member to take over. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured."
            ),
            .Para(
                "Confirm the closure. Your password and two-factor code, if enabled, are required for every account closure."
            ),
            .Heading("After closing"),
            .Para(
                "Your account is closed. Deletion finishes within minutes."
            ),
            .Para(
                "Your login is deleted after the requested family and person deletions finish. A completion email " +
                    "is attempted only when email delivery is configured; deletion does not wait for the email."
            ),
            .Para(
                "Operator erasures and older app versions default to Everything stays with the family in shared families. If you were the only owner, an active remaining member is automatically promoted: an admin first, then a member, then a viewer, longest-standing within each role."
            ),
            .Heading("What closure cannot reach"),
            .Para(
                "Copies you downloaded, and emails already sent, aren't affected."
            ),
            .Para(
                "Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login."
            ),
            .Para(
                "Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself."
            ),
            .Callout(
                .NOTE,
                "If you want to keep your login, leave a shared family and choose whether to take a copy into a " +
                    "new personal family instead of closing your account."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "admin-panel",
        category: "settings-account",
        title: "Operator console",
        summary: "The operator console is a separate app for site administration, with its own login.",
        keywords: [
            "admin", "operator", "console", "feature flags", "site admin",
            "audit", "import", "food", "ICD-10", "SNOMED",
        ],
        body: [
            .Para(
                "Site administration is for the person who runs this instance — the operator. The operator console is " +
                    "a separate app with its own URL, accounts and sessions. A patient login does not provide access to " +
                    "the console."
            ),
            .Heading("What the console can do"),
            .Bullets(
                [
                    "Instance stats — totals across the server: accounts, operators, tracked people, documents, storage, and audit events.",
                    "Patient user directory — activate or deactivate any login (which ends its sessions immediately).",
                    "Feature flags — switch features on/off across web, iOS and Android for everyone, a subset of users/families, or by country.",
                    "Operator accounts — manage who can sign in to the console and at what role.",
                    "Global audit log — every privileged action across all families plus system and operator events.",
                    "Bulk imports — load full food databases (Open Food Facts, USDA) and the complete ICD-10 and SNOMED CT code sets, searched locally with no external lookups at request time.",
                ]
            ),
            .Callout(
                .NOTE,
                "To create the first operator, the operator runs the dossiermd create-admin CLI command, " +
                    "then signs in to the console."
            ),
        ]
    ),
    HelpArticle(
        slug: "using-the-api",
        category: "settings-account",
        title: "Using the DossierMD API",
        summary: "Connect your own scripts or other software with API keys — what keys can do, how to create one safely, and how to revoke it.",
        keywords: [
            "api", "api key", "developer", "token", "script", "integration",
            "curl", "programmatic", "revoke",
        ],
        body: [
            .Para(
                "The developer API lets software you choose — a backup script, a spreadsheet " +
                    "exporter, a smart-scale bridge — read or add data in your family, using an " +
                    "API key instead of your password."
            ),
            .Callout(
                .NOTE,
                "API keys are optional. You need one only when connecting your own scripts or third-party tools."
            ),
            .Heading("Creating a key"),
            .Para("Creating a key asks for your current password and, if two-factor authentication is on, a code from your app or a recovery code."),
            .Para("If you signed in on a new device, you can create a key one hour after that."),
            .Para(
                "Open Settings → Advanced → API keys to create, view or revoke a key."
            ),
            .Steps(
                [
                    "Open Settings → Advanced → API keys and choose Create API key.",
                    "Name it after what will use it (for example \"Weight-tracking script\") and pick its access. Read only is the recommended default — it can look at data but never change it. Only grant Read & write (or specific permissions under Custom) if the tool needs to add entries.",
                    "Copy the key when it is shown. It appears exactly once — after you close the dialog it can never be viewed again (only replaced with a new key).",
                ]
            ),
            .Para(
                "Keys expire after 90 days by default (changeable under Advanced options) — a " +
                    "safety net for keys you forget about. An expired or revoked key simply stops " +
                    "working; the data it accessed is untouched."
            ),
            .Heading("Using it"),
            .Para("Send the key as a bearer token to the /api/v1 endpoints."),
            // Copy twin: shared settings-account.tsx ↔ Android HelpContent.kt.
            .Para("The API reference is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/."),
            .Heading("Staying safe"),
            .Para(
                "Treat a key like a password: it grants exactly the access you chose, to your family's data, " +
                "until it expires or you revoke it. Revoke a key in Settings → Advanced → Developer on the web, " +
                "or Settings → Advanced → API keys on Android or iOS, and it stops working immediately. " +
                "You can also check each key's recent request count there. Password change, password reset, " +
                "account recovery, email change and account closure revoke every API key automatically. " +
                "\"Sign out everywhere\" keeps API keys active; revoke them in those settings."
            ),
            // (2026-11-12): the same sweep ends AI-assistant connections. Copy twin: shared
            // settings-account.tsx ↔ Android HelpContent.kt.
            .Para("The same events disconnect every AI assistant as well. \"Sign out everywhere\" leaves AI assistants connected too."),
            .Para("A password reset that has to wait revokes keys only when it takes effect."),
            .Action("Open API keys", HelpRoutes.API_KEYS),
        ]
    ),
    // Copy twin (2026-11-12): shared settings-account.tsx ↔ Android HelpContent.kt. Each block is
    // one literal, pinned verbatim by tests/test_account_help_copy.py. The web's inline link to the
    // page is the closing action here. No appRoute: like web (no FLAG_BY_ROUTE entry), the article stays
    // visible with the feature off — it says "If you don't see it there, it is switched off".
    HelpArticle(
        slug: "ai-assistants",
        category: "settings-account",
        title: "AI assistants",
        summary: "Connect Claude or ChatGPT to your family's records: what it can see, how adding entries works, and how to disconnect.",
        keywords: ["ai", "assistant", "claude", "chatgpt", "mcp", "connector", "chatbot", "token"],
        body: [
            .Para("An AI assistant such as Claude or ChatGPT can read your family's health records and answer questions about them. If you allow it, it can also add readings, doses and calendar entries. Connect one from Settings → Advanced → AI assistants. If you don't see it there, it is switched off on your server."),
            .Heading("Connect Claude or ChatGPT"),
            .Steps(
                [
                    "Copy the connection address from the AI assistants page.",
                    "In Claude or ChatGPT, add a custom connector and paste the address.",
                    "DossierMD opens and asks you to sign in if you aren't already. Pick the family and choose Read only or Read and add entries. Read only is chosen for you.",
                    "Select Allow, and you're sent back to the assistant.",
                ]
            ),
            .Heading("Connect Claude on your computer"),
            .Para("Claude on your computer connects with a token instead of signing in. On the AI assistants page, select Create a token, give it a name, and choose its access and when it expires. The token is shown once, with a ready-made command and a ready-made settings block to copy. The settings block runs the small DossierMD bridge script (dossiermd_mcp_bridge.py): save the script on your computer and put its location in the settings block. Treat a token like a password."),
            .Heading("What an assistant can see"),
            .Para("An assistant can read the people in the family you connected and their measurements, lab results, conditions and other records, medications, calendar, sleep and exercise, and the names of their documents (not what's inside them). Private items are never shared. Cycle tracking, the journal, genetics and insurance are not available to assistants in this version."),
            .Heading("Adding entries"),
            .Para("With Read and add entries, an assistant can add one reading, one dose or one calendar entry at a time. It shows you exactly what it wants to add first, and adds nothing until you confirm. It can't change or delete anything. Readings it adds are labelled Assistant, with the assistant's name. Doses and calendar entries it adds carry no such label, so they look like ones you added yourself. If you can only view a family's records, an assistant you connect can only read."),
            .Heading("Where your data goes"),
            .Para("Before you allow an assistant, DossierMD shows where your data will be sent, for example claude.ai. That is the address of the service the assistant runs on: everything the assistant reads goes there. On the AI assistants page, a connection may say \"Data goes to\" followed by that address. Once your data is there, that service's own terms apply to it, and DossierMD can't take it back."),
            .Heading("Disconnecting"),
            .Para("Select Disconnect next to a connection on the AI assistants page and it stops working at once. If you sign in to the same assistant more than once, each sign-in is its own connection with its own access: disconnect the ones you no longer use. A token also stops when it expires. Changing or resetting your password, account recovery, changing your email address and closing your account disconnect every assistant automatically. \"Sign out everywhere\" doesn't: disconnect them on the AI assistants page."),
            .Action("Open AI assistants", HelpRoutes.AI_ASSISTANTS),
        ]
    ),
]

/// All help articles, aggregated in the same category order as web content/index.ts.
/// (HELP_ARTICLES_A carries part 1: getting-started through exercise.)
let HELP_ARTICLES: [HelpArticle] =
    HELP_ARTICLES_A + remindersCalendar + careAdmin + sharing + privacySecurity +
        backupExport + integrations + settingsAccount

private let ARTICLE_BY_SLUG: [String: HelpArticle] =
    Dictionary(uniqueKeysWithValues: HELP_ARTICLES.map { ($0.slug, $0) })
private let CATEGORY_BY_SLUG: [String: HelpCategory] =
    Dictionary(uniqueKeysWithValues: HELP_CATEGORIES.map { ($0.slug, $0) })

func helpArticle(_ slug: String?) -> HelpArticle? {
    slug.flatMap { ARTICLE_BY_SLUG[$0] }
}

func helpCategory(_ slug: String) -> HelpCategory? {
    CATEGORY_BY_SLUG[slug]
}

func articlesInCategory(_ catSlug: String) -> [HelpArticle] {
    HELP_ARTICLES.filter { $0.category == catSlug }
}

/// Is the app feature an article is ABOUT actually available to this reader? An article with no
/// `appRoute` is general guidance and always shows; one about a feature this deployment doesn't
/// ship (six ship switched off) is hidden everywhere the registry is read — category lists and
/// their counts, search hits, prev/next siblings, and opening it by slug — so the help center
/// can't advertise a page whose route bounces the reader home.
///
/// The route -> flag mapping is the CALLER's business (App/Navigation.swift derives `flagByRoute`
/// from `navGroups`, so there is no second mapping to drift). Twin: shared/src/help/context.tsx
/// `useArticleVisible`, Android ui/help/HelpContent.kt `helpArticleVisible`.
func helpArticleVisible(_ article: HelpArticle, _ isRouteEnabled: (String) -> Bool) -> Bool {
    article.appRoute.map(isRouteEnabled) ?? true
}

// Twins: shared/src/help/registry.ts and Android ui/help/HelpContent.kt.
let HELP_NO_MATCHES = "No articles match all those words. Try fewer words or browse a topic."
let HELP_NOT_FOUND = "Article not found"
let HELP_UNAVAILABLE = "This help article is unavailable."
let HELP_SEARCH = "Search help"
let HELP_BROWSE = "Browse help"

// ECMAScript whitespace, matching the web ranker (including NBSP/BOM).
func foldHelp(_ text: String) -> String {
    text.lowercased().replacingOccurrences(
        of: #"[\u0009-\u000d\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+"#,
        with: " ", options: .regularExpression
    ).trimmingCharacters(in: CharacterSet(charactersIn: " "))
}

/// AND eligibility then phrase/alias/weights/title/slug. Explicit UTF-16 ordinal order.
/// Twins: shared/src/help/registry.ts, Android ui/help/HelpContent.kt.
func rankHelpArticles(_ query: String, articles: [HelpArticle], categories: [HelpCategory], limit: Int = 20) -> [HelpArticle] {
    var terms: [String] = []
    for term in foldHelp(query).split(separator: " ").map(String.init) where !terms.contains(term) { terms.append(term) }
    guard !terms.isEmpty, limit > 0 else { return [] }
    let phrase = terms.joined(separator: " ")
    struct Hit { let article: HelpArticle; let title: String; let phrase: Bool; let alias: Bool; let score: Int }
    let hits: [Hit] = articles.compactMap { article in
        let title = foldHelp(article.title)
        let summary = foldHelp(article.summary)
        let aliases = article.keywords.map(foldHelp)
        let keywords = aliases.joined(separator: " ")
        let category = foldHelp(categories.first { $0.slug == article.category }?.title ?? "")
        guard terms.allSatisfy({ term in [title, summary, keywords, category].contains { $0.contains(term) } }) else { return nil }
        var score = 0
        for term in terms {
            if title.contains(term) { score += title.hasPrefix(term) ? 12 : 8 }
            if summary.contains(term) { score += 4 }
            if keywords.contains(term) { score += 3 }
            if category.contains(term) { score += 1 }
        }
        return Hit(article: article, title: title, phrase: title.contains(phrase), alias: terms.count > 1 && aliases.contains(phrase), score: score)
    }
    return hits.sorted { a, b in
        if a.phrase != b.phrase { return a.phrase }
        if a.alias != b.alias { return a.alias }
        if a.score != b.score { return a.score > b.score }
        if !a.title.utf16.elementsEqual(b.title.utf16) { return a.title.utf16.lexicographicallyPrecedes(b.title.utf16) }
        return a.article.slug.utf16.lexicographicallyPrecedes(b.article.slug.utf16)
    }.prefix(limit).map { $0.article }
}

func searchHelp(_ query: String, limit: Int = 20) -> [HelpArticle] {
    rankHelpArticles(query, articles: HELP_ARTICLES, categories: HELP_CATEGORIES, limit: limit)
}
