import Foundation

// Port of android ui/help/HelpContent.kt (part 1 of 2 — split to keep files reviewable;
// part 2 is HelpContentB.swift, which also holds the HELP_ARTICLES aggregate + search).
//
// The iOS help-center content registry — a faithful port of the web help center
// (web/src/help/content) via the Android registry. ONE source of help content for the
// app: the same categories and articles the web ships, expressed as plain Swift data so
// they can be searched and rendered natively.
//
// The web's rich body components (paragraphs, headings, lists, callouts, numbered steps,
// action buttons, the integration matrix) map onto the [Block] enum below. Inline
// deep-links in the web prose become [Block.Action] buttons that navigate to the
// equivalent in-app route (see [HelpRoutes]).

/// App nav routes used by help-article action buttons. Mirrors App/Navigation.swift
/// (the same strings the Android ui/AppRoot.kt NavHost uses).
enum HelpRoutes {
    static let HOME = "home"
    static let PEOPLE = "people"
    static let MEASUREMENTS = "measurements"
    static let LABS = "labs"
    static let SCREENING = "screening"
    static let DOCUMENTS = "documents"
    static let INBOX = "inbox"
    static let SUPPLEMENTS = "supplements"
    static let NUTRITION = "nutrition"
    static let EXERCISE = "exercise"
    static let SLEEP = "sleep"
    static let CYCLE = "cycle"
    static let CALENDAR = "calendar"
    static let REMINDERS = "reminders"
    static let SETTINGS = "settings"
    static let SETTINGS_EMAIL_IN = "settings?panel=email-in"
    static let API_KEYS = "api-keys"
    static let AI_ASSISTANTS = "ai-assistants"
    static let CONNECTIONS = "connections"
    static let INTEGRATIONS = "integrations"
    static let IMPORT_DATA = "import-data"
    static let YOUR_DATA = "your-data"
    static let PLAN = "plan"
    static let SUPPORT = "support"
    static let USERS = "users"
    static let HISTORY = "history"
    static let CARE_TEAM = "careteam"
    static let INSURANCE = "insurance"
    static let GENETICS = "genetics"
    static let TREATMENTS = "treatments"
    static let NEWBORN = "newborn"
    static let DATA_QUALITY = "dataquality"
    static let YEAR_REVIEW = "yearreview"
    static let HUBS = "hubs"
}

enum CalloutKind { case TIP, NOTE, WARNING }

/// Where on the support matrix a feature stands, per surface.
enum Support { case YES, PARTIAL, PLANNED, NO }

struct MatrixRow {
    let name: String
    let web: Support
    let android: Support
    let ios: Support
    let notes: String

    init(_ name: String, _ web: Support, _ android: Support, _ ios: Support, _ notes: String) {
        self.name = name
        self.web = web
        self.android = android
        self.ios = ios
        self.notes = notes
    }
}

/// A single renderable block in an article body (the Kotlin sealed interface `Block`).
enum Block {
    case Para(String)
    case Heading(String)
    case Bullets([String])
    case Steps([String])
    case Callout(CalloutKind, String)
    /// A primary ("filled") or secondary ("outline") button navigating to `route`.
    case Action(String, String, outline: Bool)
    case Matrix([MatrixRow])

    /// Default-argument shim (Swift enum cases can't carry default associated values):
    /// keeps call sites diffable against the Kotlin `Block.Action(label, route)`.
    static func Action(_ label: String, _ route: String) -> Block {
        .Action(label, route, outline: false)
    }
}

struct HelpCategory {
    let slug: String
    let title: String
    let description: String

    init(_ slug: String, _ title: String, _ description: String) {
        self.slug = slug
        self.title = title
        self.description = description
    }
}

struct HelpArticle {
    let slug: String
    let category: String
    let title: String
    let summary: String
    let keywords: [String]
    /// Primary in-app destination this article is about (a `HelpRoutes` route). Set on the
    /// articles ABOUT a flag-gated feature so `helpArticleVisible` can hide them where that
    /// feature isn't shipped. Twin: web `HelpArticle.appRoute` (shared/src/help/types.ts).
    let appRoute: String?
    let body: [Block]

    init(
        slug: String,
        category: String,
        title: String,
        summary: String,
        keywords: [String] = [],
        appRoute: String? = nil,
        body: [Block]
    ) {
        self.slug = slug
        self.category = category
        self.title = title
        self.summary = summary
        self.keywords = keywords
        self.appRoute = appRoute
        self.body = body
    }
}

/// Categories, in sidebar order — mirrors web content/index.ts.
let HELP_CATEGORIES: [HelpCategory] = [
    HelpCategory("getting-started", "Getting started", "Create your account, save your recovery phrase, and learn the basics."),
    HelpCategory("people-tree", "People & family tree", "Add people, relationships, and build your health tree."),
    HelpCategory("records-documents", "Records & documents", "Conditions, medications, allergies, and uploaded files."),
    HelpCategory("measurements-labs", "Measurements & labs", "Track vitals over time and record lab/test results."),
    HelpCategory("supplements", "Supplements", "Record your supplements, log doses, and review adherence."),
    HelpCategory("nutrition-sleep", "Nutrition, sleep & cycle", "Food diary, goals, sleep and menstrual-cycle tracking."),
    HelpCategory("exercise", "Exercise", "Log strength & cardio workouts, set weekly goals, and track training."),
    HelpCategory("reminders-calendar", "Reminders & calendar", "Appointments, recurring reminders, and notifications."),
    HelpCategory("care-admin", "Care team & admin", "Providers, insurance, newborn logging, and data-quality tools."),
    HelpCategory("sharing", "Sharing & connections", "Connect families and share documents or reports with a physician."),
    HelpCategory("privacy-security", "Privacy & security", "Encryption, where your data lives, your recovery phrase, and the audit log."),
    HelpCategory("backup-export", "Backup & export", "Portable archives, exports, and restoring your data."),
    HelpCategory("integrations", "Integrations", "Import health data and what's supported where."),
    HelpCategory("settings-account", "Settings & account", "Units, coding, members, and closing your account."),
]

// --- Getting started ---------------------------------------------------------

private let gettingStarted: [HelpArticle] = [
    HelpArticle(
        slug: "welcome",
        category: "getting-started",
        title: "What is DossierMD?",
        summary: "Organise your medical records and family health history, with sensitive details encrypted at rest.",
        keywords: ["overview", "intro", "about", "what is", "privacy"],
        body: [
            .Para(
                "DossierMD helps you organise your own and your family's health information. You can record " +
                    "conditions, medications and allergies; upload documents and scans; track vitals, lab results, " +
                    "supplements, nutrition and sleep; build a family health tree; and choose which information to share " +
                    "with a doctor. Sensitive health details are encrypted at rest and decrypted through an audited " +
                    "process when needed."
            ),
            .Heading("Privacy, family history and your data"),
            .Bullets(
                [
                    "Encryption. Your medical details are encrypted with a key unique to your family.",
                    "Family history. Track relatives and hereditary conditions, and connect with other families' trees without sharing keys.",
                    "Backup and export. Download a readable copy of your data, or use an encrypted backup for recovery.",
                ]
            ),
            .Action("Go to your dashboard", HelpRoutes.HOME),
        ]
    ),
    HelpArticle(
        slug: "create-account",
        category: "getting-started",
        title: "Create your account",
        summary: "Sign up on the web, verify your email, and save your recovery phrase.",
        keywords: ["sign up", "register", "new account", "family name", "terms", "consent", "18 or older"],
        body: [
            .Para("Create your account and save the recovery phrase before adding your health information."),
            .Steps(
                [
                    "Open the sign-up page in the web app and enter your email, a strong password (at least 12 characters), your name, and the country where you live.",
                    "Give your family a name. A \"family\" is your private space — even if it's just you. You can invite others later if your plan allows it.",
                    "Tick the three confirmations: \"I confirm that I am 18 or older.\", \"I agree to the Terms of Service and acknowledge the Privacy Policy.\" (the form links to both when the service provides them), and \"I explicitly consent to … storing and processing my health data to provide the record-keeping features I choose to use.\" (the form names who runs the service). Create account stays disabled until all three are ticked.",
                    "After you sign up we email you a 6-digit code (and a link). Enter the code, or open the link and enter your password, to finish creating your account. Your recovery phrase is shown after that step.",
                    "Save your recovery phrase. Write it down — with it you can reset a forgotten password without losing your records.",
                ]
            ),
            .Callout(
                .WARNING,
                "This recovery phrase is shown once. Save it before continuing — see \"Save your recovery phrase\"."
            ),
            .Para("Creating an account from an invitation, or from a link to set up your own account when someone hands your record over to you, asks for the same three confirmations."),
        ]
    ),
    HelpArticle(
        slug: "save-your-recovery-phrase",
        category: "getting-started",
        title: "Save your recovery phrase",
        summary: "The 24-word phrase shown at sign-up is the key to recovering your data.",
        keywords: ["recovery", "mnemonic", "24 words", "lost password", "forgot password", "backup key"],
        body: [
            .Para(
                "When you register, DossierMD shows a 24-word recovery phrase. Because your " +
                    "data is encrypted, this phrase is how you reset a forgotten password without " +
                    "losing your records when you have no other signed-in device. If you " +
                    "run your own server, it also restores your data from a backup or onto a new one."
            ),
            .Bullets(
                [
                    "Write it down on paper, or store it in a password manager.",
                    "Keep it somewhere only you can reach — anyone with it could restore your data.",
                    "It's shown once and never stored in a form we can read back.",
                ]
            ),
            .Para("If you lose the phrase while you still have access, an owner or admin can issue a replacement in Settings → Security after entering their current password. Save the new phrase securely. Replacing it invalidates the old phrase for future recovery; older backups still need the phrase they were created with."),
            .Callout(
                .NOTE,
                "A forgotten password needs another way to reach your keys: another signed-in " +
                    "device, your recovery phrase, or the 72-hour recovery where the server " +
                    "offers it. If another owner of the family holds its keys, they can share the " +
                    "records with you again after a reset. An encrypted backup requires its " +
                    "matching recovery phrase to restore."
            ),
        ]
    ),
    HelpArticle(
        slug: "the-basics",
        category: "getting-started",
        title: "Find your way around",
        summary: "Use the dashboard and navigation, and add your first person.",
        keywords: ["navigation", "dashboard", "home", "first steps", "menu"],
        body: [
            .Para(
                "The dashboard shows upcoming reminders, calendar events, recent activity and a family overview. Use " +
                    "the navigation to open areas such as People & tree, Documents and Supplements. The navigation layout " +
                    "varies by device."
            ),
            .Heading("Start by adding a person"),
            .Para(
                "Most things in DossierMD attach to a person — you, a child, or a relative. Add yourself " +
                    "first, then anyone whose health you want to track."
            ),
            .Action("Go to People", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "not-medical-advice",
        category: "getting-started",
        title: "DossierMD doesn't give medical advice",
        summary: "What DossierMD is (a record-keeping tool) and what it isn't (a medical device or " +
            "a source of medical advice).",
        keywords: [
            "medical advice", "diagnosis", "disclaimer", "not a medical device", "informational",
            "screening", "reference range", "emergency", "regulation",
        ],
        body: [
            .Para(
                "DossierMD is a personal health record-keeping tool. It helps you store, organise, and " +
                    "share your own and your family's health information. It is not a medical device, and " +
                    "it does not provide medical advice, diagnosis, or treatment."
            ),
            .Heading("What the numbers and labels mean"),
            .Para(
                "Throughout the app you'll see reference ranges, \"normal\" bands, blood-pressure and BMI " +
                    "categories, lab-result flags, screening-questionnaire scores, and hereditary-risk " +
                    "indicators. These are informational only — general guidance computed from your data and " +
                    "public reference values. They can be wrong for your situation, your lab may use different " +
                    "ranges, and they are not a diagnosis."
            ),
            .Callout(
                .WARNING,
                "Always consult a qualified healthcare professional for any medical decision, and never " +
                    "disregard or delay professional advice because of something you saw here. In an " +
                    "emergency, contact your local emergency number."
            ),
            .Heading("Screening questionnaires"),
            .Para(
                "Tools like PHQ-9 or GAD-7 are screening aids, not diagnostic tests. A score is a starting " +
                    "point for a conversation with a professional — nothing more."
            ),
            .Para(
                "You'll be asked to acknowledge this once when you first sign in, and you'll see short " +
                    "reminders next to interpretive figures across the app."
            ),
        ]
    ),
    // Twin: shared/src/help/content/getting-started.tsx ↔ Android ui/help/HelpContent.kt — identical voice article copy.
    HelpArticle(
        slug: "voice-logging",
        category: "getting-started",
        title: "Log by voice",
        summary: "Say what to log — a dose, a reading, your mood, a meal or a workout — then check it and confirm.",
        keywords: ["voice", "speak", "microphone", "mic", "dictate", "hands-free", "say"],
        body: [
            .Para("Use the microphone and say what happened. DossierMD turns it into a card for you to check. Nothing is saved until you tap Confirm & log. In the browser, the button is called Confirm & save."),
            .Para("On Android and iOS, press and hold + to start talking straight away."),
            .Heading("What you can say"),
            .Bullets(
                [
                    "Medications and supplements — \"I took my vitamin D\".",
                    "Readings — \"weight is 82 kilos\", \"blood pressure 120 over 80\", \"glucose 5.6\" — and " +
                        "your own custom series by name, like \"energy 7\".",
                    "Water, sleep and doses — \"drank two glasses of water\", \"slept from 11pm to 6:30am\", " +
                        "\"8 units of NovoRapid\".",
                    "Mood and journal — \"mood 4\", \"I feel anxious\".",
                    "Symptoms — \"migraine 7 out of 10\", \"I have a headache\".",
                    "Food — \"had two eggs on toast for breakfast\".",
                    "Exercise — \"ran 5 km in 28 minutes\", \"30 minutes of yoga\".",
                ]
            ),
            .Heading("When, who, and several at once"),
            .Bullets(
                [
                    "Say when: \"yesterday\", \"this morning\" or \"at 7:30 pm\" — up to 30 days back.",
                    "Say who: \"Emma's temperature is 38.5\" logs it for Emma.",
                    "Say several things at once — \"took my vitamin D and magnesium\" — and each becomes its own " +
                        "row. Untick any you don't want.",
                ]
            ),
            .Heading("Check it before it's saved"),
            .Para("Each row shows what will be saved, for whom and when. If a word was misheard, fix it under What I heard (Heard on phones) and choose Re-read, or change the type, the measurement, the person, the time or any value. A reading that looks unusual asks you to confirm it first (Save anyway in the browser), and after saving you can choose Undo. A mood or note added to your journal isn't undone this way — edit it on the Journal page."),
            .Callout(.NOTE, "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection. Offline, log from the page itself. In the browser, recording stops when you pause. You can always type instead."),
        ]
    ),
    HelpArticle(
        slug: "voice-capture",
        category: "getting-started",
        title: "Voice capture",
        summary: "What it can log and how to correct it.",
        keywords: [
            "voice", "microphone", "mic", "speak", "dictation", "speech", "log by voice",
            "review", "misheard", "transcript",
        ],
        body: [
            .Para(
                "Tap the microphone to log something by speaking instead of typing — \"I took my " +
                    "vitamin D\", \"weight is 82 kilos\", \"slept 7 hours\". A type-instead field is " +
                    "always there too, for when speech isn't available or you'd rather not talk out loud."
            ),
            .Para("On Android and iOS, press and hold + to start talking straight away."),
            .Heading("What it can log"),
            .Bullets(
                [
                    "A supplement or medication dose",
                    "A measurement, such as weight, blood pressure or a glucose reading",
                    "Water",
                    "Sleep",
                    "A one-off dose you're not tracking as a regular supplement",
                    "Mood and journal",
                    "Symptoms",
                    "Food",
                    "Exercise",
                ]
            ),
            .Heading("Nothing saves until you confirm"),
            .Para(
                "After you speak, a review card shows what was heard and who it's for. Check the " +
                    "fields, edit anything that's wrong, then confirm to save it to that person's " +
                    "record — or dismiss the card and nothing is written."
            ),
            .Heading("If it misheard you"),
            .Para(
                "Edit the fields directly on the review card, or tap Start over and try again — by " +
                    "voice, or by typing it instead."
            ),
            .Callout(
                .NOTE,
                "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection."
            ),
        ]
    ),
]

// --- People & tree -----------------------------------------------------------

private let peopleTree: [HelpArticle] = [
    // ↔ shared help people-tree.tsx / Android HelpContent.kt: own-account-move-out.
    HelpArticle(
        slug: "own-account-move-out",
        category: "people-tree",
        title: "Moving to your own family",
        summary: "Take a copy of your record into your own family and choose what stays behind.",
        keywords: ["move out", "graduation", "own account", "connection", "retention"],
        body: [
            .Para("A person with a login moves themselves out. An owner or admin cannot move out another login's person. For a managed person without a login, send a hand-their-record-over invitation; the recipient confirms the code sent to their email and sets up their own account. You send them the link yourself, because it holds the key to their record and no email contains it. A link can't move a journal or anything else kept private."),
            .Para("Choose Full copy, Placeholder, or Placeholder with hereditary history for what stays behind. Their private journal travels with them and is sealed in the old family. Save the new family's recovery phrase when it is shown once to the person leaving."),
            .Heading("Staying connected"),
            .Para("Both flows offer Send a connection request, on by default. The other family must accept the request and confirm the person before sharing starts. A suggestion does not confirm anyone. Review pending requests and person links on Connections.")
        ]
    ),
    HelpArticle(
        slug: "add-a-person",
        category: "people-tree",
        title: "Add a person",
        summary: "Add yourself and relatives, and relate each new person to anyone already in your family.",
        keywords: ["add", "person", "relative", "member", "new person", "family member", "father", "mother"],
        body: [
            .Para(
                "Almost everything in DossierMD attaches to a person — you, a child, or a relative. Add " +
                    "yourself first, then anyone whose health or family history you want to track. A relative does " +
                    "not need an account; you can record their conditions, medications and allergies on their behalf."
            ),
            .Heading("Relate them to anyone"),
            .Para(
                "When you add someone, you say how they relate to a member you already have — and it does not " +
                    "have to be you. The dialog reads \"[relation] of [member]\", so you can add a Father of your " +
                    "partner just as easily as a parent of your own. The person and the relationship edge are created together."
            ),
            .Heading("Gendered terms pre-fill sex"),
            .Para(
                "Choosing a gendered term sets the person's sex at birth for you — Father fills in male, Sister " +
                    "fills in female, and so on. It is just a starting guess, so you can change it before saving."
            ),
            .Callout(
                .TIP,
                "Only parent, sibling and partner are real connections in the tree. You express indirect " +
                    "relations by relating to the right person: a grandmother is the \"Mother of one of your parents\", " +
                    "and an aunt is the \"Sister of a parent\". Add the in-between person first if they are not there yet."
            ),
            .Action("Go to People and tree", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "family-tree",
        category: "people-tree",
        title: "Your family tree",
        summary: "View your relatives as a graph or an accessible list, labelled by their relationship to you.",
        keywords: ["tree", "family tree", "graph", "diagram", "generations", "kinship", "relatives", "view"],
        body: [
            .Para(
                "On the People and tree page, the Tree tab opens by default. It shows everyone you have added " +
                    "and how they connect."
            ),
            .Heading("Two ways to look"),
            .Bullets(
                [
                    "Graph. A classic family-tree diagram. Partners sit side by side with a marriage line, and their children descend from the couple to the next row.",
                    "List. An accessible view grouped by how closely each person is related to you — handy with a screen reader or on a small screen.",
                ]
            ),
            .Heading("Labelled by relationship"),
            .Para(
                "Each node is labelled by its derived kinship to you — Father, Daughter, Grandfather, Aunt, " +
                    "even Father-in-law — worked out from the connections you have drawn, not from a label typed at " +
                    "creation time. Half and adopted relations are reflected too."
            ),
            .Para(
                "The diagram lays people out by generation, one row per level: your parents above you, " +
                    "grandparents above them, your children below. Tap any person to open their page, where their " +
                    "records, measurements, documents and relationships live."
            ),
            .Action("Open your tree", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "relationships",
        category: "people-tree",
        title: "Edit relationships",
        summary: "Add, remove and refine a person's connections — including half-siblings and adopted relatives.",
        keywords: [
            "relationship", "edit", "parent", "child", "sibling", "partner",
            "half-sibling", "adopted", "step", "biological",
        ],
        body: [
            .Para(
                "Open anyone's page from the tree and find the Relationships card. It lists that person's " +
                    "connections from their point of view — Parent, Child, Partner and Sibling — and lets you add or " +
                    "remove them. This is the place to fix a connection drawn the wrong way, or to flesh out a branch later."
            ),
            .Steps(
                [
                    "Open a person's page from the tree or people list.",
                    "On the Relationships card, choose Parent, Child, Partner or Sibling and pick the other person.",
                    "Save — the tree updates immediately for everyone in your family.",
                ]
            ),
            .Heading("Half-siblings"),
            .Para(
                "When you add a sibling, a \"share parents\" option is on by default, which puts them under the " +
                    "same parents as a full sibling. Turn it off to record a half-sibling instead — they share only " +
                    "one parent, and the tree labels them accordingly."
            ),
            .Heading("Adopted and step relatives"),
            .Para(
                "A parent or sibling edge has a \"Biological relative\" toggle (on by default). Turn it off for " +
                    "an adopted or step relationship: the person still appears in the tree and is shown as \"Adopted …\", " +
                    "but no hereditary risk travels along that link."
            ),
            .Callout(
                .NOTE,
                "These choices change hereditary reach. Full blood relatives carry condition risk between them; " +
                    "half-relatives count as blood but share fewer ancestors, and non-biological relatives carry none. " +
                    "That is what keeps your family history accurate."
            ),
            .Action("Open family history", HelpRoutes.HISTORY, outline: true),
        ]
    ),
    HelpArticle(
        slug: "managed-vs-login",
        category: "people-tree",
        title: "Managed people vs. logins",
        summary: "Most relatives are managed by you; invite one to claim their own profile when they want an account.",
        keywords: ["managed", "login", "invite", "claim", "child", "grandparent", "account", "user", "carer"],
        body: [
            .Para(
                "People in your family come in two kinds. Knowing the difference helps you decide who needs an " +
                    "account and who you simply track."
            ),
            .Heading("Managed people"),
            .Para(
                "A managed person has no login — a young child, a grandparent, or any relative you record on " +
                    "behalf of. You add them, fill in their history, and manage everything for them. Most people in a " +
                    "tree are managed, and that is completely fine; they never need to sign in."
            ),
            .Heading("People with a login"),
            .Para(
                "Someone with a login signs in and sees the family themselves. If a managed relative later wants " +
                    "their own account, you can invite them to claim their exact profile. When they accept, the person " +
                    "you already created becomes theirs — so every measurement, record and document you logged for them " +
                    "carries straight over, with nothing re-entered. Logins are for adults: if their recorded date " +
                    "or year of birth shows they're under 18, you can invite them once they turn 18."
            ),
            .Callout(
                .NOTE,
                "One account belongs to exactly one family. An invited relative joins your family as their only " +
                    "one, rather than juggling several. To link two separate households' trees instead, see " +
                    "\"Connect with another family\"."
            ),
            .Action("Manage your people", HelpRoutes.PEOPLE),
        ]
    ),
]

// --- Records & documents -----------------------------------------------------

private let recordsDocuments: [HelpArticle] = [
    HelpArticle(
        slug: "understand-record", category: "records-documents",
        title: "Understand a record and its evidence",
        summary: "Choose source passages, review evidence, and understand the limits of saved explanations.",
        keywords: ["explanation", "understand", "evidence", "context", "basic", "offline"],
        body: [
            .Para("When your operator makes this feature available, choose Understand this record from a medical record, document, lab panel, medication, or supplement. All medical-record types are supported, including older medication and lab-result entries. Check the person, title, and recorded date before reading."),
            .Para("Start with Using this record. Choose specific parts reveals the source fields or passages; keep at least one primary passage selected. Add related records offers dated records for the same person with the reason they are suggested. Nothing is included automatically. You can change the selection and request a new result while the previous saved result remains labelled separately."),
            .Para("A generated explanation starts with What this record says, followed by Terms explained, the plan recorded in the document or record, What remains unclear, and Questions to take to an appointment. Related-source connections are separate. The recorded plan describes what was documented at that time; it is not a new instruction. Definitions are reference material, not evidence that a diagnosis is true. This feature does not diagnose, recommend treatment, interpret scans, or invent instructions."),
            .Para("Numbered View source buttons show exact selected text with its source title and date. Show original opens the original only when you ask; closing it returns to your reading. Selected fields are not the full source. For documents, coverage limits stay visible and About this explanation holds extraction details. If a file preview cannot be read, use the extracted text or download the original. Android opens ordinary document files in the system viewer; web and iOS use their existing previews."),
            .Para("Compare with an earlier record lets you explicitly choose one other record for the same person. The comparison shows literal changes, unchanged details and anything that cannot be compared, with evidence from each selected side. A higher or lower number does not mean improvement or worsening. Missing values mean Not recorded in this selection. Unknown dates, different tests or units and incomplete selections can prevent a comparison; no model is needed."),
            .Para("Suggested appointment questions belong to a generated explanation, not to the source record. Authorised editors can save up to three existing suggestions with that explanation or remove them. Saved appointment questions includes accessible older explanations and lets you return to their evidence. Saved with this explanation means the selection is shared with people who already have access, not a private note or a calendar event."),
            .Para("A source marked private cannot be processed. Changing a source or access can make a saved result unavailable. Read-only family members can read authorised saved explanations, comparisons and questions but cannot create, delete or change them."),
            .Para("If generation is unavailable, Original text and details shows selected source fields and available product definitions without generating a summary. A failed generation is shown as a failure. The feature is disabled by default while model and human review gates remain pending. The public demo can show synthetic basic saved reads and literal comparisons only when an operator explicitly targets it; demo reads never generate and demo writes stay denied."),
            .Para("Native apps can retain encrypted saved explanations, comparisons and selected questions offline. Offline access cannot confirm later source or permission changes, and original document files are not saved in this vault. Saving or removing questions requires a live authorised connection. Account or family changes clear the explanation cache. The web clears its explanation query and mutation data at those boundaries, including while the reader is closed."),
            .Para("Encrypted backups retain explanation data. Portable archives include eligible saved explanations, literal comparisons, selected appointment questions and their citations in the offline viewer, with current-check or historical labels. Imported explanations remain historical copies; they are not newly generated or verified clinical advice. The offline viewer cannot generate, change saved questions, contact a model, or open external reference links.")
        ]
    ),
    HelpArticle(
        slug: "record-conditions",
        category: "records-documents",
        title: "Record a condition, medication, or allergy",
        summary: "Add diagnoses, prescriptions, allergies and more to any person, with dates and details.",
        keywords: [
            "condition", "diagnosis", "medication", "prescription", "allergy",
            "intolerance", "record", "dose", "reaction",
        ],
        body: [
            .Para(
                "Health records live on each person. Open someone from People & tree, then add a record from " +
                    "their page. Pick the type that fits — condition or diagnosis, medication, allergy, intolerance, " +
                    "procedure, visit, immunization, or a plain note."
            ),
            .Steps(
                [
                    "Open the person and choose Add record.",
                    "Select a type and give it a title (e.g. \"Asthma\" or \"Amoxicillin\").",
                    "Set the date it started or occurred. Add an end date if it has resolved or a course has finished; leave it blank for something ongoing.",
                    "Fill in any type-specific details, then save.",
                ]
            ),
            .Heading("Type-specific details"),
            .Bullets(
                [
                    "Medications capture dose, unit, frequency, route, prescriber, and whether to take with food.",
                    "Allergies and intolerances capture the reaction and its severity.",
                ]
            ),
            .Callout(
                .TIP,
                "Not sure of the exact day? Enter your best guess and tick \"Approximate date\" — the date then " +
                    "shows with a leading ~ everywhere it appears."
            ),
            .Para(
                "The title and details are encrypted; only the type and dates are stored in plain form so your " +
                    "timelines can be ordered. Mark a record private to keep it out of automated processing and sharing. " +
                    "Your own readable exports and portable archives can still include it."
            ),
            .Callout(
                .TIP,
                "Star a condition hub to keep it one tap away: starred hubs appear under Shortcuts on your " +
                    "home screen and, unless the record is marked private, in the app icon's shortcut menu."
            ),
            .Action("Go to People & tree", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "coded-conditions",
        category: "records-documents",
        title: "Coded conditions (ICD-10 / SNOMED)",
        summary: "Match a condition or allergy to a standard medical code — while free text always works.",
        keywords: [
            "icd-10", "icd10", "snomed", "code", "coding", "taxonomy",
            "autocomplete", "standard", "vocabulary",
        ],
        body: [
            .Para(
                "When you add a condition or allergy, the title field is an autocomplete. As you type, it " +
                    "suggests standard medical terms and tags each one with the code it would apply under your " +
                    "family's preferred taxonomy — ICD-10 or SNOMED CT."
            ),
            .Heading("How coding gets applied"),
            .Bullets(
                [
                    "Pick a suggestion whose name exactly matches your entry and the record is saved with that standard code attached.",
                    "The dialog confirms this live — it shows \"Coded as ICD-10/SNOMED <code>\" when a match is applied, or \"saved as free text\" otherwise.",
                    "Free text always works. If nothing fits, just type your own wording and save — coding is optional, never required.",
                ]
            ),
            .Callout(
                .NOTE,
                "Codes make your records conform to a recognised vocabulary for future processing and sharing, " +
                    "but the code and its description are kept just as private as the title — they're encrypted alongside it."
            ),
            .Para(
                "Choose which standard to use (ICD-10, SNOMED, or none) in Settings. Operators can load the " +
                    "full ICD-10 and SNOMED code sets so the autocomplete searches far beyond the common terms."
            ),
            .Action("Open Settings", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "upload-documents",
        category: "records-documents",
        title: "Upload documents and scans",
        summary: "Store PDFs, images and reports encrypted at rest, filter them, and link them to conditions.",
        keywords: [
            "upload", "document", "pdf", "image", "report", "scan",
            "zip", "password", "filter", "link",
        ],
        body: [
            .Para(
                "The Documents area holds your files — lab PDFs, letters, discharge summaries, photos of " +
                    "paperwork, and more. Every file is encrypted at rest under your family's key; only basic " +
                    "metadata (filename, type, date, size) stays in plain form so lists and filters work without " +
                    "unlocking anything."
            ),
            .Heading("Uploading"),
            .Steps(
                [
                    "Choose a file, pick the person it belongs to, and set a type and date.",
                    "Save — it appears in the list immediately and can be previewed or downloaded in-app.",
                ]
            ),
            .Para(
                "Every file is checked for viruses before it can be opened or shared. This usually takes a " +
                    "few seconds, or a minute or two if the checker was idle. If a file doesn't pass, it's " +
                    "removed and you'll get a notification."
            ),
            .Heading("Find what you need"),
            .Para(
                "Filter the list by person, type, or year, and link a document to a condition so the two stay " +
                    "connected — the file then shows up on that record, and the record on the file."
            ),
            .Callout(
                .TIP,
                "Upload a .zip and it unpacks into one document per file. A password-protected PDF or Office " +
                    "file is detected on upload — you're prompted for the password once, the file is decrypted and " +
                    "stored, and you never need the password again."
            ),
            .Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ]
    ),
    HelpArticle(
        slug: "view-dicom",
        category: "records-documents",
        title: "View medical imaging (DICOM)",
        summary: "Browse DICOM scans with a series viewer and an advanced viewer for the full toolkit.",
        keywords: [
            "dicom", "imaging", "scan", "x-ray", "ct", "mri",
            "series", "cornerstone", "viewer", "window level",
        ],
        body: [
            .Para(
                "DossierMD can show DICOM medical images right in the app — no separate software — with files " +
                    "decrypted on the fly through the secure boundary, never sent anywhere. On the web there are two " +
                    "viewers; the iOS app shows slices in a scrollable series and falls back to download for " +
                    "compressed studies."
            ),
            .Heading("Series viewer (default)"),
            .Para(
                "The lightweight default is a scrollable image stack: drag the slider, use the arrows, or scroll " +
                    "to move through slices, with automatic window/level. It renders uncompressed images and " +
                    "browser-native JPEG instantly."
            ),
            .Heading("Advanced viewer"),
            .Para(
                "On the web, an advanced Cornerstone3D viewer handles compressed transfer syntaxes (JPEG 2000, " +
                    "JPEG-LS and others) with left-drag window/level, right-drag zoom, middle-drag pan, and wheel to " +
                    "scroll the stack."
            ),
            .Callout(
                .NOTE,
                "Some compressed or multi-frame slices the lightweight viewer can't draw will offer download " +
                    "instead — open the advanced viewer on the web, or download and use a desktop DICOM tool."
            ),
            .Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ]
    ),
    HelpArticle(
        slug: "document-collections",
        category: "records-documents",
        title: "Scan studies and collections",
        summary: "Upload a whole folder or zip of DICOM slices as one collection and browse the series together.",
        keywords: [
            "collection", "folder", "study", "series", "dicom",
            "slices", "zip", "scan study", "group",
        ],
        body: [
            .Para(
                "A scan study is often dozens or hundreds of DICOM slices that belong together. A collection " +
                    "keeps them grouped as one item instead of flooding your document list with loose files."
            ),
            .Heading("Create a collection"),
            .Steps(
                [
                    "On the Documents page, choose to upload a collection.",
                    "Pick a folder (the picker sends every file inside) or a single .zip — the zip is unpacked into the same collection.",
                    "Name it, choose the person, and upload. Every file is encrypted at rest like any other.",
                ]
            ),
            .Heading("Browsing"),
            .Para(
                "Collections appear as cards in Documents (with a file count and total size), separate from " +
                    "loose files. Open a card to step through its slices in order, and use the DICOM viewers to read " +
                    "the study."
            ),
            .Callout(
                .TIP,
                "Removing a collection never destroys the files — you can delete the slices too, or just ungroup " +
                    "them back into loose documents."
            ),
            .Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ]
    ),
    // TWIN: shared/src/help/content/records-documents.tsx "email-in" and Android
    // ui/help/HelpContent.kt. Visible Email-in help blocks stay identical on all clients.
    HelpArticle(
        slug: "email-in",
        category: "records-documents",
        title: "Forward emails into DossierMD",
        summary: "Send results, letters and appointment emails to your own address, then file them from your Inbox.",
        keywords: [
            "email", "forward", "forwarding", "inbox", "email in", "appointment",
            "results", "letter", "ics", "gmail", "outlook", "auto-forward", "private",
        ],
        appRoute: HelpRoutes.INBOX,
        body: [
            .Para(
                "Email in gives your login its own private address. Anything you forward to it waits in " +
                    "your Inbox until you file it — nothing is added to anyone's record until you say so."
            ),
            .Heading("Turn it on"),
            // TWIN: shared/src/help/content/records-documents.tsx ↔ Android ui/help/HelpContent.kt (email-in).
            .Para("Turn on Email-in to get your forwarding address, then add the address you will forward from."),
            .Steps(
                [
                    "Open Settings → Email in, or the empty Inbox.",
                    "Review the current email-processing policy, including where emails are processed and how long the provider keeps them.",
                    "Choose Agree and turn on Email-in, or Not now to leave setup without changing anything.",
                    "Copy your new forwarding address and update any forwarding rules to use it.",
                    "Under Trusted senders, add and confirm the addresses you will forward from. Your verified sign-in email needs no additional link.",
                ]
            ),
            .Action("Settings → Email in", HelpRoutes.SETTINGS_EMAIL_IN),
            .Para("Check your sender address for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval."),
            .Para("Emails from this confirmed address can be processed automatically when sender checks pass."),
            .Para("You chose to accept this sender. Emails can be processed automatically when sender checks pass."),
            .Para("If Settings shows this warning, follow it: This server doesn't check attachments for viruses. Only open files you were expecting."),
            .Heading("Forward something"),
            .Para(
                "Forward the email as you normally would. From a confirmed or accepted sender it can be processed automatically when sender checks pass: " +
                    "we keep the email and its real attachments, drop logos and tracking images, suggest who " +
                    "it's about, and look for appointments (including calendar invites). Anything from an " +
                    "address you haven't trusted waits, unopened, under From an unknown sender until you " +
                    "accept it."
            ),
            .Callout(
                .TIP,
                "Most mail apps can forward automatically with a rule — for example, every message from " +
                    "your lab's portal. Look for Rules, Filters or Forwarding in your mail settings. Some " +
                    "providers first send a confirmation code to the forwarding address: it arrives in your " +
                    "Inbox under From an unknown sender, with the code in its subject."
            ),
            .Para(
                "Files that can run code — such as programs, scripts, shortcuts, disk images, macro-enabled Office " +
                    "files and web pages — are blocked and never kept."
            ),
            .Heading("File it"),
            .Para(
                "Open the email in your Inbox, check the person, choose which attachments to keep and what " +
                    "to do with any appointment, then choose File. The email and each attachment you keep are " +
                    "saved as separate documents, each with the type you chose, and any lab values go to " +
                    "the usual review. Items you don't file are deleted after 30 days; the original always " +
                    "stays in your mailbox. You can also add an appointment, a new medication or a medication " +
                    "change from the same screen — it's saved when you file."
            ),
            .Callout(
                .NOTE,
                "Add #private to the subject to keep an email private — we won't read it, and whatever you " +
                    "file from it is never analysed or auto-shared."
            ),
            .Action("Inbox", HelpRoutes.INBOX),
        ]
    ),
    HelpArticle(
        slug: "genetics",
        category: "records-documents",
        title: "Record genetic test results",
        summary: "Record gene variants, classifications and zygosity, with processing excluded by default.",
        keywords: [
            "genetics", "gene", "variant", "dna", "brca", "pathogenic",
            "zygosity", "carrier", "genetic",
        ],
        appRoute: HelpRoutes.GENETICS,
        body: [
            .Para(
                "The Genetics page records variant-level results from a clinical panel or a consumer " +
                    "test — gene, variant notation, zygosity, the lab's classification (e.g. " +
                    "\"pathogenic\"), and the associated condition. It's person-scoped: pick the " +
                    "person first with the top-bar switcher."
            ),
            .Callout(
                .NOTE,
                "Genetic results can reveal sensitive information about you and your blood relatives. They are " +
                    "encrypted on the server and excluded from processing by default. Structured genetic variants are not " +
                    "included in the assistant, family-history sharing or shared physician reports. They are included in " +
                    "encrypted backups and your own portable archive; the portable archive is decrypted, so store it " +
                    "securely."
            ),
            .Para(
                "A classification reflects a lab's interpretation at the time of testing and can " +
                    "change over time — discuss any result with a clinician or genetic counsellor."
            ),
            .Action("Go to Genetics", HelpRoutes.GENETICS),
        ]
    ),
    HelpArticle(
        slug: "build-your-own-hub",
        category: "records-documents",
        title: "Build your own hub",
        summary: "Arrange the readings, medications, labs and notes that matter for a condition — or a goal — on one page.",
        keywords: ["hub", "dashboard", "condition", "customize", "tile", "template", "layout"],
        body: [
            .Para(HubCopy.HELP_TEMPLATES),
            .Para(HubCopy.HELP_BUILDER),
            .Steps([
                "Open Condition hubs from the menu, or the Hubs section on a person's page.",
                "Choose New hub, give it a name, and start blank or from a template. You can link it to a condition.",
                "Open the hub and choose Customize.",
                "Choose Add tile, pick what the tile shows, and check the live preview before adding it.",
                "Use each tile's menu to move it up or down, change its size, or remove it, then choose Save.",
            ]),
            .Heading("Kinds of tile"),
            .Bullets([
                "At a glance — a number (latest, average, lowest, highest, count or % in range), a chart, adherence, a lab trend, sleep, mood, appointments or a note.",
                "Analysis — an overlay of up to four series on one time axis, a correlation between two series, or a comparison of two periods (including before and after a medication change).",
                "Condition panels — glucose time in range, insulin, carbs, the trigger finder, stand tests, episodes, questionnaire scores, documents, screening and medications.",
            ]),
            .Callout(
                .TIP,
                "Most tiles use the hub window unless marked Own window. " + HubCopy.TRIGGER_WINDOW + " " + HubCopy.STAND_WINDOW
            ),
            .Callout(.NOTE, "Editing needs a connection. Offline, your hubs still open with the data saved on this device."),
            .Para(
                "Building and customising hubs may not be switched on for every account yet; viewing hubs works " +
                    "wherever condition hubs are available."
            ),
            .Action("Open condition hubs", HelpRoutes.HUBS),
        ]
    ),
]

// --- Measurements & labs -----------------------------------------------------

private let measurementsLabs: [HelpArticle] = [
    HelpArticle(
        slug: "track-measurements",
        category: "measurements-labs",
        title: "Track a measurement over time",
        summary: "Log vitals like weight, blood pressure or glucose on a person and watch them trend.",
        keywords: [
            "measurement", "vitals", "weight", "blood pressure", "glucose",
            "height", "bmi", "time series", "reading",
        ],
        body: [
            .Para(
                "Measurements are your own readings over time — weight, height, blood pressure, blood glucose, " +
                    "temperature and more. Each one belongs to a person, so you can keep a separate history for " +
                    "everyone in your family."
            ),
            .Heading("Log a reading"),
            .Steps(
                [
                    "Open a person from People and find the Measurements card.",
                    "Tap Log measurement, pick the metric (weight, blood pressure, glucose…), enter the value and its unit, and choose the date. For blood pressure you enter both the systolic and diastolic numbers.",
                    "Save. The new reading is added to that metric's series and the chart updates.",
                ]
            ),
            .Callout(
                .NOTE,
                "Only the date, metric type and unit are stored in the clear so a series can be ordered and " +
                    "filtered. The actual values are encrypted with your family's key."
            ),
            .Heading("Reading the card"),
            .Para(
                "The metric dropdown opens to whichever metric has the most recent reading, with the latest " +
                    "value shown beside it. Switch metrics to chart a different series. If you have both a recent " +
                    "weight and height, the card also shows an estimated BMI. Expand Recent readings to see or delete " +
                    "individual entries."
            ),
            .Action("Go to People", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "measurement-charts",
        category: "measurements-labs",
        title: "Reading charts and trends",
        summary: "How the trend chart works, including touch details and paired blood-pressure lines.",
        keywords: ["chart", "trend", "graph", "tooltip", "systolic", "diastolic", "plot"],
        body: [
            .Para(
                "Every metric with data draws a simple line chart on the person's Measurements card, plotting " +
                    "each reading by date so you can see the direction of travel at a glance."
            ),
            .Heading("Touch for details"),
            .Para(
                "Touch and drag along the chart and the nearest point lights up with its exact value and date. " +
                    "This makes it easy to read off a specific entry without expanding the list below."
            ),
            .Heading("Blood pressure"),
            .Para(
                "Blood pressure is a paired reading, so its chart draws two lines at once — systolic and " +
                    "diastolic — over the same dates. Both points are shown together when you touch the chart, so you " +
                    "can see how the pair moves over time."
            ),
            .Callout(
                .TIP,
                "The value axis scales to your readings, so even small changes are visible. In Measurements, when " +
                    "fewer than 5 readings are in view, the chart spans the whole window you picked instead of " +
                    "stretching them to fill it, so a single reading shows where it sits in time. Use the metric " +
                    "dropdown above the chart to switch which series is plotted."
            ),
            .Action("Open a person", HelpRoutes.PEOPLE),
        ]
    ),
    HelpArticle(
        slug: "lab-results",
        category: "measurements-labs",
        title: "Record lab and test results",
        summary: "Enter lab panels with reference ranges and abnormal flags, and trend an analyte over time.",
        keywords: [
            "lab", "labs", "test results", "panel", "analyte", "reference range",
            "abnormal", "flag", "hba1c", "lipid", "blood count", "loinc",
        ],
        body: [
            .Para(
                "Lab results are the clinician-reported side of your data — values from a lab or doctor — as " +
                    "distinct from the vitals you track yourself. They arrive in panels: a test event on a date, like " +
                    "a one-off HbA1c, a lipid panel or a full blood count. The Lab results screen (under Records) " +
                    "lists everyone's panels — filter by person or panel type, or show only panels with abnormal flags."
            ),
            .Heading("Panels and analytes"),
            // TWIN: shared/src/help/content/measurements-labs.tsx ↔ Android ui/help/HelpContent.kt
            // (lab-results: no promise of automatic critical flags).
            .Para(
                "A panel groups one or more analytes (the individual things measured). Each analyte carries its " +
                    "value and unit, a reference range, and a flag: low or high when the value falls outside that " +
                    "result's own range, or the flag printed on the report, such as critical, when you record it."
            ),
            .Heading("Add a panel"),
            .Steps(
                [
                    "On the Lab results screen pick a person and tap Add lab panel (or use the Lab results section on a person's page).",
                    "Pick a panel template. The built-in catalog pre-fills the usual analytes with their canonical units and suggested adult reference ranges. Change each range to match the report; a range you leave unchanged is labelled suggested.",
                    "Set the collection date and fill in each value (the flag previews live). If the report marks a result, for example as critical, choose that under Flag on the report. Optionally link the panel to its source document.",
                ]
            ),
            .Heading("Trend one analyte"),
            .Para(
                "With a person selected, pick a single analyte and chart it across panels, so you can watch one value " +
                    "— say HbA1c — move across many test dates. Panel names, notes and each result's details are " +
                    "encrypted; only the analyte name, date and source stay in the clear so trends can be assembled."
            ),
            .Callout(
                .TIP,
                "Use lab panels for results handed to you by a lab; use measurements for readings you take at home."
            ),
            .Action("Open lab results", HelpRoutes.LABS),
        ]
    ),
    HelpArticle(
        slug: "episodes",
        category: "measurements-labs",
        title: "Log episodes, flares and bouts of illness",
        summary: "Track bounded events — a migraine attack, an asthma flare, a dose of flu — with duration and severity.",
        keywords: [
            "episode", "flare", "attack", "migraine", "seizure", "hypo", "asthma", "severity",
            "flu", "cold", "illness", "infection", "stomach bug",
        ],
        body: [
            .Para(
                "Measurements are points and records are diagnoses; an episode is a bounded event — " +
                    "\"started 14:00, lasted 3 hours, severity 7, resolved\". Use the Episodes screen " +
                    "(under Track) for migraine attacks, asthma flares, IBD flares, seizures, hypos " +
                    "and panic attacks — and equally for one-off bouts of ordinary illness: a week of " +
                    "flu, a stomach bug, a UTI. Or any kind you type yourself."
            ),
            .Heading("Log an episode"),
            .Steps(
                [
                    "On Episodes, tap Log episode and pick (or type) the kind.",
                    "Set when it started and how long it lasted — or tick Still ongoing and end it later with one tap.",
                    "Optionally rate the severity 0–10 and add a note (what happened, what helped).",
                ]
            ),
            .Heading("What you get back"),
            .Para(
                "A severity-over-time chart and a monthly frequency view per kind — the numbers a " +
                    "clinician asks for. Episodes also appear on your Medical history timeline, so a " +
                    "week of flu sits in the dated record alongside visits and tests. Everything about " +
                    "an episode — including what kind it was — is encrypted; only the timing is stored " +
                    "in the clear so lists stay fast."
            ),
            .Action("Open episodes", "episodes"),
        ]
    ),
    HelpArticle(
        slug: "custom-metrics",
        category: "measurements-labs",
        title: "Custom metrics and glucose analytics",
        summary: "Track anything by name with a custom metric, and read Libre-style glucose analytics.",
        keywords: [
            "custom metric", "other", "glucose", "cgm", "libre", "time in range",
            "gmi", "a1c", "units", "mmol",
        ],
        body: [
            .Para("If the metric you want isn't in the standard list, you can track anything by name."),
            .Heading("Log a custom metric"),
            .Steps(
                [
                    "On the Measurements card, tap Log measurement and choose Other as the metric.",
                    "Give it a name (for example \"Peak flow\" or \"Ketones\") and a unit, then enter the value.",
                    "Reuse the exact same name next time and the readings group into one series with its own chart, just like a built-in metric.",
                ]
            ),
            .Callout(
                .TIP,
                "Keep the name and unit consistent across readings so they trend together rather than splitting " +
                    "into separate series."
            ),
            .Heading("Glucose analytics"),
            .Para(
                "When a person has blood-glucose readings, an extra Glucose analytics card appears on their " +
                    "page. It computes Libre-style figures over a window you choose (7, 14, 30 or 90 days): a Time in " +
                    "Ranges breakdown, average glucose, GMI (an estimated A1c) and glucose variability. It works " +
                    "whether you log readings by hand or import them in bulk from a CGM."
            ),
            .Callout(
                .NOTE,
                "Because readings are stored as discrete values rather than a continuous trace, the percentages " +
                    "approximate true time-in-range and are labelled accordingly."
            ),
            .Action("Connect a data source", HelpRoutes.INTEGRATIONS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "measurements-page-ranges",
        category: "measurements-labs",
        title: "The Measurements page & reference ranges",
        summary: "Chart any metric in one place, and choose your own ranges (glucose, blood pressure, heart rate…) from a suggestion or your clinician's numbers.",
        keywords: [
            "measurements page", "reference range", "your range", "target", "glucose range",
            "bmi range", "heart rate range", "band", "threshold", "edit range", "choose a range",
            "suggested range",
        ],
        body: [
            .Para(
                "The Measurements screen is the one place to review a person's vitals: pick a person and a metric, " +
                    "chart the series with the 7D / 14D / 30D / 90D / 1Y / All / Custom selector, and see recent " +
                    "readings — without hopping between profile cards. The Measurements card on a person's page is a " +
                    "compact summary that links here with Open."
            ),
            .Heading("Choosing a window"),
            .Para(
                "When you open a metric, the window widens if needed to the narrowest one that holds its latest " +
                    "reading, so an older reading is never hidden behind an empty chart. Once you pick a window " +
                    "yourself, switching metrics keeps it. If your latest reading is older than the window you pick, " +
                    "the chart says when it was and offers a button that widens the window to include it."
            ),
            .Para(
                "For most metrics the analytics show only what the readings can support: one reading gets no " +
                    "statistics, 2–4 readings get the key figures (such as latest, average and range), and the " +
                    "median, spread and patterns appear once the window holds 5 readings — or 5 days, for daily " +
                    "totals such as steps."
            ),
            .Heading("Your range"),
            .Para(
                "A reading is only compared with a range that you chose. Until you choose one, a metric shows no " +
                    "shaded band and no \"within / above / below your range\" label — it says \"No reference range\". " +
                    "Some fixed checks still run on their own: blood pressure staging, the glucose time-in-range " +
                    "summary and the urgent-reading warnings. Where the app has a general adult reference (for " +
                    "example heart rate or blood glucose) or one based on a condition in the person's record, it " +
                    "offers it as a suggestion with a Choose a range button. For metrics with no suggestion, such " +
                    "as weight or a custom metric, the button reads Edit range. The suggestion is only a starting " +
                    "point and is never applied for you."
            ),
            .Heading("Choose or change a range"),
            .Para(
                "Use the range your clinician gave you if you have one. The suggestion is general information, not " +
                    "medical advice. Once you have a range, readings are labelled \"Within your range\", " +
                    "\"Above your range\" or \"Below your range\". With only a Low or only a High, a reading can be " +
                    "Above or Below your range, but never Within it."
            ),
            .Steps(
                [
                    "Open Measurements, choose the person and the metric, then tap Choose a range (or Edit range " +
                        "if there is no suggestion).",
                    "Tap Use suggested range to accept the suggestion, or enter a Low and High (and optionally a " +
                        "Target line). Leave a field blank for no limit on that side.",
                    "Save. The chart shades your band and labels readings Within, Above or Below your range. To " +
                        "stop comparing, open Edit range, tap Remove my range and confirm.",
                ]
            ),
            .Para(
                "Use suggested range only fills the sides you haven't set — anything you entered, including a target " +
                    "line, stays — and it works from your saved range, so it ignores edits you haven't saved yet. " +
                    "When you already have a range, the editor leaves its blank sides blank. Remove my range asks " +
                    "you to confirm first. Choosing, editing and removing a range need permission to edit this " +
                    "person's data."
            ),
            .Callout(
                .NOTE,
                "Ranges are your own choice, not a diagnosis, and are set per person. They're stored as plain " +
                    "thresholds (not personal health data), so they aren't encrypted the way your readings are — " +
                    "and they ride along in your portable archive."
            ),
            .Action("Open Measurements", HelpRoutes.MEASUREMENTS),
        ]
    ),
    HelpArticle(
        slug: "reading-a-correlation",
        category: "measurements-labs",
        title: "Reading a correlation",
        summary: "What a correlation tile shows, what it can't, and why it sometimes says there isn't enough data yet.",
        keywords: ["correlation", "link", "pattern", "r", "association", "hub", "analysis"],
        body: [
            .Para(
                "A correlation tile pairs two of your series day by day — for example hours of sleep and mood — " +
                    "and shows how closely they move together."
            ),
            .Bullets([
                "Each dot is one day with a value for both series. A measurement's day value is its average for that day; totals like steps use the day's total.",
                "r runs from −1 to 1. Near 0 means no consistent pattern; closer to 1 or −1 means the two move together more consistently, in the same or opposite direction.",
                "The 95% range around r shows how sure the estimate is. When that range includes 0 the tile says \"No clear link\" — the pattern could easily be chance.",
                "\"Pair each day with the next day\" compares one day's first series with the next day's second series.",
            ]),
            .Callout(
                .NOTE,
                "An association, not a cause. Two things moving together doesn't mean one causes the other — something " +
                    "else may drive both. Talk to your clinician before changing anything."
            ),
            .Para("The tile needs at least 14 days that have both values. Until then it shows how many days it has so far."),
            .Para("Days are counted in your time zone when your data allows it, otherwise in UTC — the tile says which."),
        ]
    ),
]

// --- Supplements -------------------------------------------------------------

private let supplements: [HelpArticle] = [
    HelpArticle(
        slug: "build-stack",
        category: "supplements",
        title: "Build your supplement stack",
        summary: "Add the vitamins and supplements you take, with dose, schedule, dose times and optional reminders.",
        keywords: [
            "supplement", "stack", "vitamin", "add", "dose", "frequency", "schedule",
            "specific days", "cycle", "dose times", "catalog", "custom", "with food", "regimen",
        ],
        body: [
            .Para(
                "Your stack is the list of vitamins, minerals and supplements you take regularly. Building it " +
                    "lets you log doses, get reminders, and review how consistent you've been over time. Names and " +
                    "doses are encrypted, like the rest of your health data."
            ),
            .Heading("Adding one"),
            .Steps(
                [
                    "On the Supplements page, open Add supplement. Either Search the catalog of common supplements (which pre-fills the name, dose and form) or use the Custom tab to type your own.",
                    "Set the dose and unit (mg, IU, mcg, …), then choose how often you take it: Every day, Specific days (for example Monday, Wednesday and Friday, or every other week), Every few days, Monthly (on a day from 1 to 28), an On/off cycle (for example 21 days on, 7 off), or As needed.",
                    "Under Times, add one row per dose — up to 12 a day. Each row has a clock time and an optional label such as With breakfast or At bedtime; picking a label fills in a typical time you can change. Quick picks set common patterns (Once a day, Twice a day, With meals, …), and Every few hours… spaces doses evenly between two times.",
                    "Choose a food relationship under \"Food\" — with food, on an empty stomach, before food, after food, or with water.",
                    "Optionally turn on Remind me at these times. The summary line under the schedule (for example \"Mon, Wed, Fri · 08:00\") shows what you've set before you save it to your stack.",
                ]
            ),
            .Callout(
                .TIP,
                "Tick \"Save to my supplements for next time\" on the Custom tab to keep a supplement in your " +
                    "personal catalog, so adding it again later is one tap."
            ),
            .Para(
                "Tracking for someone else? If your family has more than one person, use the person selector at " +
                    "the top of the page to switch whose stack you're editing. Open any item's menu to edit, " +
                    "deactivate (keeps the history but stops reminders; reactivating it turns them back on), or " +
                    "delete it."
            ),
            .Action("Open Supplements", HelpRoutes.SUPPLEMENTS),
        ]
    ),
    HelpArticle(
        slug: "log-doses",
        category: "supplements",
        title: "Log doses and catch up",
        summary: "Tap Log dose once per dose; remove a dose from its chip; and backfill missed days with one tap.",
        keywords: [
            "log", "dose", "taken", "track", "backfill", "catch up",
            "missed", "history", "undo", "remove", "supply", "refill", "running low",
        ],
        body: [
            .Para(
                "Logging is additive: every time you take a dose, tap Log dose once. It never caps or replaces — " +
                    "three taps means three doses. Each logged dose is kept as a separate entry, whether your schedule is " +
                    "once a day or several times."
            ),
            .Heading("Today"),
            .Bullets(
                [
                    "Each dose you log today appears as a small chip showing the time it was taken. To undo one, tap the ✕ on its chip — that removes just that one dose.",
                    "The progress text (e.g. \"1/2 today\") only shows where you are against the doses your schedule expects today. It turns green and adds a check once the target is met, but it never stops you logging more. On a day your schedule skips it says Not due today. Both go by the date in the schedule's time zone — the same day its reminders use.",
                    "From anywhere in the app, + → Dose lists the medications and supplements the person you're viewing already tracks — pick one to log a dose of it.",
                    "Took it at an odd time, or want a precise timestamp? Use Earlier… to log a dose at a chosen past date and time.",
                ]
            ),
            .Heading("Catching up after you forgot"),
            .Para(
                "Open Intake history on a supplement to see a 30-day dot strip — one square per day, filled when " +
                    "a dose was logged. The strip is click-to-backfill:"
            ),
            .Steps(
                [
                    "Tap a missed past day (an empty square) to log a dose dated to that day.",
                    "Tap a logged day (a filled square) to remove a dose from it.",
                ]
            ),
            .Callout(
                .TIP,
                "Forgot to log for a few days? Just tap each missed square — one tap per day brings your record " +
                    "up to date in seconds."
            ),
            // TWIN: shared/src/help/content/supplements.tsx "Tracking your supply" ↔ Android
            // ui/help/HelpContent.kt — the same words; tests/test_regimen_help_copy.py pins the claims on all three.
            .Heading("Tracking your supply"),
            .Para(
                "When you add or edit a medication or supplement, open Track supply and turn on Track how much I " +
                    "have. Enter how many you have now and how much each dose uses. Doses you log for that item " +
                    "count against your supply, so its card shows how much is left and, for something you take on " +
                    "a schedule, roughly when it will run out."
            ),
            .Bullets(
                [
                    "Tap Refilled when you get more, then enter or confirm how much it added.",
                    "Tap Count… to enter exactly how many you have. A count replaces the running total.",
                    "A dose logged with a different amount, such as 250 mg when the usual dose is 500 mg, counts as half a dose. If the amount can't be read, the dose counts in full. Doses on a person's Doses card aren't linked to an item, so they don't count.",
                    "Supply history lists your counts, refills and changes to how much a dose uses, each in the unit it was recorded in. You can remove the latest count, or a refill added after it. A count entered when you changed the unit can't be removed.",
                ]
            ),
            .Para(
                "The card says Running low when 7 days or fewer are left or, for something you take as needed, " +
                    "when 5 doses' worth or fewer are left. You can change either number. Your doses card on Home " +
                    "also lists your items that are running low or have run out. An item you keep private gets no " +
                    "alert, but its own card still says when it's running low. Other items also get an alert in the " +
                    "notifications bell, and on Android a phone notification. The app checks for these when " +
                    "you open it, and alerts never arrive overnight."
            ),
            .Action("Open your stack", HelpRoutes.SUPPLEMENTS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "supplement-reminders",
        category: "supplements",
        title: "Supplement reminders",
        summary: "One reminder per dose time, on the days your schedule says, at that clock time in the schedule's time zone.",
        keywords: [
            "reminder", "notification", "remind", "calendar", "twice daily",
            "schedule", "nudge", "time", "clock time", "time zone",
        ],
        body: [
            .Para(
                "When you turn on Remind me at these times for a supplement, DossierMD creates one recurring " +
                    "reminder per dose time, on the days your schedule says — every day, specific weekdays, every " +
                    "few days, monthly, or the \"on\" days of a cycle. A twice-daily supplement can nudge you at, " +
                    "say, 08:00 and 20:00. Every dose needs a time while reminders are on."
            ),
            .Heading("Reminders arrive at their clock time"),
            .Para(
                "Dose times are clock times in the schedule's time zone. A new schedule takes yours — the one " +
                    "set in Settings → Profile, or your device's if you haven't set one — and keeps it: editing the " +
                    "item later, on any device or by anyone in your family, doesn't move its reminders. The " +
                    "schedule editor shows which zone the times are in. An 08:00 reminder appears around 08:00 " +
                    "there — never earlier in the day."
            ),
            .Callout(
                .NOTE,
                "Reminders set up before dose schedules existed show up at the start of their day instead. Open " +
                    "the item and save it once to give them their clock time."
            ),
            .Heading("Where reminders show up"),
            .Bullets(
                [
                    "On the calendar, alongside appointments and other events.",
                    "On the Reminders tab.",
                    "In your notifications (the bell in the header), when a reminder comes due.",
                ]
            ),
            .Heading("Reminders and logging are decoupled"),
            .Para(
                "A reminder is just a prompt — it doesn't record anything by itself. Each dose you log clears " +
                    "that day's earliest reminder, so a dose you've already taken isn't reminded again. You can also mark " +
                    "a supplement reminder done straight from the calendar, which logs a dose for that day."
            ),
            .Callout(
                .NOTE,
                "Changing the schedule or its times replaces the whole set of reminders, and turning reminders " +
                    "off clears them. Deactivating an item stops its reminders; reactivating it turns them back on. " +
                    "Edit the supplement to adjust them any time."
            ),
            .Action("View all reminders", HelpRoutes.REMINDERS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "adherence",
        category: "supplements",
        title: "Adherence review",
        summary: "A 30-day, schedule-aware percentage shows how consistently you've taken each supplement.",
        keywords: [
            "adherence", "consistency", "percentage", "30 days", "compliance",
            "review", "history", "twice daily", "schedule",
        ],
        body: [
            .Para(
                "Each active supplement shows a 30-day adherence bar and percentage — how consistently you've taken " +
                    "it over the last month. The colour shifts from red to amber to green to help you review the " +
                    "proportion of scheduled doses recorded."
            ),
            .Heading("How it's calculated"),
            .Bullets(
                [
                    "It's schedule-aware: the target is the doses your schedule expects on each day. A twice-daily supplement needs two doses a day to reach 100%, not one, and days your schedule skips — the days between Monday, Wednesday and Friday doses, or the off days of a cycle — don't count against you.",
                    "A new supplement isn't penalised for days before it started — only the days it was actually active count toward the total. Days it was paused don't count either.",
                    "A dose still due today doesn't count as missed until the day is over.",
                    "A skipped dose counts as not taken, like a missed one. Your history lists it as Skipped, so you can tell the two apart.",
                    "After you change the schedule, only the days since the change count, so the percentage may go away until there is enough new history.",
                    "An as-needed supplement has no fixed target, so it shows \"As needed\" instead of a percentage.",
                    "A scheduled supplement with no dose due in the last 30 days — say a Monday-only item added on a Wednesday — shows no percentage until a dose falls due.",
                ]
            ),
            .Para(
                "Because the number is built from your logged doses, keeping the log current is what keeps it " +
                    "accurate — so backfill any days you missed. Turning on reminders can help you remember scheduled " +
                    "doses."
            ),
            .Callout(
                .TIP,
                "Open Intake history on a supplement to see the day-by-day strip and recent doses behind the " +
                    "percentage — and to fill in any gaps."
            ),
            .Action("Review your stack", HelpRoutes.SUPPLEMENTS, outline: true),
        ]
    ),
]

// --- Nutrition & sleep -------------------------------------------------------

private let nutritionSleep: [HelpArticle] = [
    HelpArticle(
        slug: "food-diary",
        category: "nutrition-sleep",
        title: "Log food and track nutrition",
        summary: "Keep a day-by-day food diary grouped by meal, with a calorie ring and macro bars.",
        keywords: [
            "nutrition", "food", "diary", "calories", "macros", "protein",
            "carbs", "fat", "meal", "serving", "diet",
        ],
        body: [
            .Para(
                "The Nutrition page is a food diary. Pick a day with the date arrows, and log what you ate under " +
                    "Breakfast, Lunch, Dinner or Snacks. Everything is totalled into a per-day calorie ring and macro " +
                    "bars for protein, carbs and fat."
            ),
            .Heading("Add a food"),
            .Steps(
                [
                    "Open Nutrition and choose the day, then press Add food on a meal.",
                    "On the Search tab, type a food (e.g. banana or chicken). Results come from the built-in catalog plus any custom foods you've saved.",
                    "Pick a result, then set the amount. You can size it by number of servings or, when the food has a weight or volume, switch the unit to enter it directly (e.g. 150 g instead of 1.5 servings).",
                    "Check the calorie and macro preview, then press Add to diary.",
                ]
            ),
            .Heading("Custom foods"),
            .Para(
                "Can't find something? Use the Custom tab to enter a name and the nutrients per serving — handy " +
                    "for home cooking like \"Mum's lasagne.\" Tick Save to my foods and it will show up in search next time."
            ),
            .Callout(
                .NOTE,
                "Food names and nutrients are encrypted. Only the day and meal are kept in the clear so a day " +
                    "can be assembled without unlocking your data."
            ),
            .Action("Open the food diary", HelpRoutes.NUTRITION),
        ]
    ),
    HelpArticle(
        slug: "nutrition-goals",
        category: "nutrition-sleep",
        title: "Nutrition goals and macros",
        summary: "Set a daily calorie and macro target per person and watch your 14-day trend.",
        keywords: [
            "goal", "target", "calories", "macros", "protein", "carbs", "fat",
            "trend", "units", "metric", "imperial",
        ],
        body: [
            .Para(
                "A goal turns your diary into a daily target. The calorie ring fills toward it and each macro " +
                    "bar shows how close you are."
            ),
            .Heading("Set a goal"),
            .Steps(
                [
                    "On the Nutrition page, pick the person (top of the page) you want a goal for.",
                    "Press Goal and enter a daily calorie target plus protein, carbs and fat in grams, then save.",
                    "Log food as usual — the ring and bars now measure each day against that goal.",
                ]
            ),
            .Para(
                "Each person has their own goal, so a household member's targets never mix with yours."
            ),
            .Heading("The 14-day calorie trend"),
            .Para(
                "Below the day view, a trend chart sums a chosen nutrient per day across the recent window (up " +
                    "to 14 days), so you can see whether you're trending toward your target rather than judging a " +
                    "single day. Switch the metric between calories, protein, carbs and fat."
            ),
            .Callout(
                .TIP,
                "Food units (metric or imperial) come from your Settings or onboarding and only change how " +
                    "serving sizes are shown and entered (g vs oz, ml vs fl oz). They are separate from your body " +
                    "units for height and weight. Calories always stay kcal and macros stay grams in both systems."
            ),
            .Action("Food and nutrition units", HelpRoutes.SETTINGS, outline: true),
        ]
    ),
    HelpArticle(
        slug: "estimate-food",
        category: "nutrition-sleep",
        title: "Estimate a meal from a photo or a description",
        summary: "Describe what you ate, or photograph the plate, and get a proposed set of entries to check before saving.",
        keywords: [
            "estimate", "photo", "picture", "camera", "describe", "approx",
            "approximate", "ai", "guess", "meal photo",
        ],
        body: [
            .Para(
                "You can describe a meal in a sentence to get proposed food entries to review and save. Photo " +
                    "estimates are also available when your server has a vision model configured."
            ),
            .Heading("Describe what you ate"),
            .Steps(
                [
                    "Open Nutrition, tap Add food on a meal, and choose the Estimate tab.",
                    "Type it the way you'd say it — \"two eggs, wholemeal toast and a black coffee\". Amounts help (\"200g chicken\", \"8 oz of chicken\", \"half an avocado\") but aren't required.",
                    "Tap Estimate. Each food we recognised comes back as its own line, with the numbers from our food database. Anything we couldn't match is shown as we heard it so you can fix or skip it.",
                    "Check the lines, remove anything wrong, and save. Nothing is written until you confirm.",
                ]
            ),
            .Callout(
                .NOTE,
                "Description estimates use a text parser to match your words against the server's food catalog. They " +
                    "require a connection to DossierMD, but no external AI service."
            ),
            .Heading("Photograph the plate"),
            .Para(
                "If your server has been set up with a vision model, a camera button appears next to the " +
                    "description box. Take the picture and the same review step follows: proposed lines, yours to " +
                    "correct, saved only when you confirm. No camera button means this server has no vision model " +
                    "configured — the description box still works."
            ),
            .Heading("Where your photo goes"),
            .Para(
                "Before it is stored, every photo is stripped of its hidden metadata — including the GPS coordinates " +
                    "phones attach — shrunk, and re-saved. It is then encrypted with your family's key. Authorised " +
                    "viewing, photo estimation and your own portable archive can read the photo."
            ),
            .Callout(
                .NOTE,
                "If your server is set up to use an outside AI provider for photos, we ask you first, name the " +
                    "provider, and only send the picture itself — never your name, your age, your other entries or " +
                    "anything else from your record. You can withdraw that at any time."
            ),
            .Heading("Why some entries say \"Approx\""),
            .Para(
                "An estimated entry is marked Approx in your diary, and each day says roughly how much of its " +
                    "calories were estimated rather than measured or looked up. A barcode scan uses catalog data for a " +
                    "product; an estimate can also be uncertain about the food and portion size. These labels preserve " +
                    "that distinction in your diary and in reports that include estimated rows."
            ),
            .Action("Open the food diary", HelpRoutes.NUTRITION),
        ]
    ),
    HelpArticle(
        slug: "barcode-scan",
        category: "nutrition-sleep",
        title: "Scan a barcode",
        summary: "Look up packaged food in your server's catalog by scanning or entering its barcode.",
        keywords: [
            "barcode", "scan", "camera", "upc", "ean", "packaged food",
            "lookup", "ios", "android",
        ],
        body: [
            .Para(
                "Scanning a packaged food's barcode prefills its name and nutrients so you can log it in a tap. " +
                    "Open Add food on the Nutrition page and use the Barcode option at the top of the Search tab."
            ),
            .Heading("How it works on each device"),
            .Bullets(
                [
                    "iOS and Android apps: tap to scan with the camera — barcodes are read on-device and the food is looked up automatically.",
                    "Web: type or paste the barcode number and press Look up. On browsers that support it, a Scan button opens the camera and reads the code for you.",
                ]
            ),
            .Callout(
                .NOTE,
                "Lookups read the local food database on your own server — there is no per-lookup call to an outside " +
                    "food-data provider."
            ),
            .Para(
                "If a code isn't found, the catalog may not be loaded with that product yet. You can search by " +
                    "name instead, or add it once on the Custom tab. To stock the database with millions of products, " +
                    "see \"Food databases\"."
            ),
            .Action("Open the food diary", HelpRoutes.NUTRITION),
        ]
    ),
    HelpArticle(
        slug: "sleep-tracking",
        category: "nutrition-sleep",
        title: "Track your sleep",
        summary: "Log one entry per night and watch duration, quality and awakenings trend over time.",
        keywords: [
            "sleep", "night", "bedtime", "wake", "duration", "quality", "awakenings",
            "latency", "nocturia", "insomnia", "reminder", "shift work",
        ],
        body: [
            .Para(
                "The Sleep page keeps a nightly journal. You log one entry per night — dated by the morning you " +
                    "woke up — and the page turns it into trends."
            ),
            .Heading("Log a night"),
            .Steps(
                [
                    "Open Sleep and press Log sleep.",
                    "Set the night-of date (the morning you woke), then your bedtime and wake time — duration is worked out for you. A bedtime later than your wake time is taken as the previous evening.",
                    "Rate quality from 1 to 5, and note how many times you woke and how many times you got up to urinate (nocturia). Add a short note if you like, then save.",
                ]
            ),
            .Heading("Your sleep analytics"),
            .Para(
                "Choose a window of 7, 30 or 90 nights to see summary tiles — average duration, quality, time " +
                    "to fall asleep (latency), awakenings and nights logged — plus a trend chart you can switch " +
                    "between metrics, and an average bedtime, wake time and consistency rating."
            ),
            .Heading("A nightly reminder"),
            .Para(
                "In \"Remind me to log sleep\", pick a time and either Every day or Specific days. The weekday " +
                    "chips suit shift work — pick only the days you want a nudge. The reminder shows up in your " +
                    "reminders and notifications, and tapping it opens the sleep logger. Use Clear reminder to stop it."
            ),
            .Callout(
                .NOTE,
                "Times, ratings and your journal are encrypted. If you track sleep for another person, switch to " +
                    "them with the person picker at the top."
            ),
            .Action("Open sleep tracking", HelpRoutes.SLEEP),
        ]
    ),
    HelpArticle(
        slug: "cycle-tracking",
        category: "nutrition-sleep",
        title: "Track your menstrual cycle",
        summary: "Log periods, symptoms and mood, and get next-period and fertile-window predictions from your own history.",
        keywords: [
            "cycle", "menstrual", "period", "flow", "ovulation", "fertile", "fertility",
            "pms", "symptoms", "mood", "cramps", "luteal", "follicular", "reminder",
            "intimacy",
        ],
        body: [
            .Para(
                "The Cycle page tracks periods and how you feel across the month. You log a day's flow, " +
                    "symptoms and mood, and it works out your cycle day, current phase, and a prediction of your " +
                    "next period and fertile window from your own history."
            ),
            .Heading("Where intimacy logs go"),
            .Para(
                "Log intimacy saves to your own day's entry. To see your intimacy days, open the Intimacy page, " +
                    "or choose View intimacy history in the Log intimacy window. " +
                    "No period tracking is needed, and you can keep Cycle hidden. " +
                    "Intimacy stays out of reports and assistant answers; your own backups and portable archive keep it."
            ),
            .Heading("Log a day"),
            .Steps(
                [
                    "Open Cycle. The editor defaults to today — pick any date to log or edit it.",
                    "Set the flow (spotting, light, medium, heavy, or none), tap any symptoms (cramps, headache, bloating…) and a mood, add a note, and save. Re-saving a day updates it.",
                    "Optionally, under Fertility & temperature, record your basal body temperature, an ovulation (LH) test result, cervical mucus and whether you had sex — useful when trying to conceive or confirming ovulation.",
                ]
            ),
            .Heading("Predictions & insights"),
            .Para(
                "Once you've logged a couple of periods, the status bar shows your cycle day, phase, a next-period " +
                    "window (a range, wider when your cycles vary), and your fertile window. The calendar marks " +
                    "period, predicted-period, fertile and ovulation days, and the insights card shows your average " +
                    "cycle and period length and how regular your cycles are — with a note when cycles are irregular. " +
                    "If you log temperature, a BBT chart shows the post-ovulation rise, and Symptom patterns by phase " +
                    "surfaces tendencies like \"headaches mostly in your luteal phase\". Predictions improve as you log more."
            ),
            .Heading("A daily reminder"),
            .Para(
                "In \"Daily reminder\", pick a time and we'll nudge you to log each day; the reminder shows in your " +
                    "reminders and clears itself once you've logged that day. Tapping it opens the cycle logger."
            ),
            .Callout(
                .NOTE,
                "Your flow, symptoms, mood and notes are encrypted, and all predictions are computed on your " +
                    "device. Predictions are estimates from your history, not contraception guidance or medical " +
                    "advice; cycles vary, so check with a clinician with any concerns."
            ),
            .Action("Open cycle tracking", HelpRoutes.CYCLE),
        ]
    ),
]

// --- Exercise ----------------------------------------------------------------

private let exercise: [HelpArticle] = [
    HelpArticle(
        slug: "log-workout",
        category: "exercise",
        title: "Log a workout",
        summary: "Record strength and cardio in one place — add exercises, log your sets, and reuse last time's numbers.",
        keywords: [
            "exercise", "workout", "log", "strength", "cardio", "set", "rep", "weight",
            "run", "gym", "training",
        ],
        body: [
            .Para(
                "The Exercise page is a day-by-day training diary that handles both strength " +
                    "(sets, reps, weight) and cardio (distance, duration) in one place. The fields " +
                    "adapt to whatever exercise you add. Your numbers and exercise names are encrypted."
            ),
            .Action("Log a workout", HelpRoutes.EXERCISE),
            .Heading("Logging one"),
            .Steps(
                [
                    "On the Exercise page, tap Log workout. Give it a name and pick a type.",
                    "Search the exercise library and tap a result to add it — anything not listed can be added as free text.",
                    "Log your sets: weight × reps for lifts, distance and/or duration for cardio. Add more sets, set each set's type, and mark it done.",
                    "Save. The workout appears under that day and feeds your weekly summary and volume trend.",
                ]
            ),
            .Callout(
                .TIP,
                "When you add an exercise you've done before, its sets are pre-filled from last time. Adjust them to " +
                    "match the workout you completed. Warm-up and unfinished sets are excluded from your training volume " +
                    "by default."
            ),
            .Para(
                "Tracking for someone else? Use the person selector at the top to switch whose " +
                    "diary you're logging. Each workout can be edited or deleted from its card."
            ),
        ]
    ),
    HelpArticle(
        slug: "exercise-goal",
        category: "exercise",
        title: "Weekly goal & training trends",
        summary: "Set a weekly active-minutes / workouts target and watch volume, sessions, and the trend over time.",
        keywords: [
            "goal", "weekly", "active minutes", "150", "who", "volume", "trend", "progress",
            "consistency",
        ],
        body: [
            .Para(
                "Your goal is weekly, following the WHO guideline of at least 150 active minutes a " +
                    "week. The \"This week\" card shows a ring for active minutes plus your workouts, " +
                    "working-set count, and total lifting volume."
            ),
            .Action("Set your goal", HelpRoutes.EXERCISE),
            .Heading("What's tracked"),
            .Bullets(
                [
                    "Active minutes & workouts this week, against your targets — tap Goal to adjust them.",
                    "Training volume (sets × reps × weight) per day, charted over 14 / 30 / 90 days.",
                    "A compact Exercise card on each person's page shows recent sessions and links back here.",
                ]
            ),
            .Callout(
                .NOTE,
                "Everything — volume, estimated one-rep-max, personal bests — is calculated on your " +
                    "device from your logged sets, never stored on the server. The more you log, the " +
                    "more useful the trends become."
            ),
        ]
    ),
]

/// Part-1 aggregate — consumed by HELP_ARTICLES in HelpContentB.swift (the per-category
/// arrays above stay file-private, matching the Kotlin file-level privates).
let HELP_ARTICLES_A: [HelpArticle] =
    gettingStarted + peopleTree + recordsDocuments + measurementsLabs + supplements +
        nutritionSleep + exercise
