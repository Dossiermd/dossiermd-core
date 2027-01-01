package com.dossiermd.ui.help

import com.dossiermd.ui.REGIMEN_PRIVACY_COPY

import com.dossiermd.ui.HubCopy

/**
 * The Android help-center content registry — a faithful port of the web help center
 * (web/src/help/content). ONE source of help content for the app: the same
 * categories and articles the web ships, expressed as plain Kotlin data so they can be
 * searched and rendered natively.
 *
 * The web's rich body components (paragraphs, headings, lists, callouts, numbered steps,
 * action buttons, the integration matrix) map onto the [Block] sealed type below. Inline
 * deep-links in the web prose become [Block.Action] buttons that navigate to the
 * equivalent in-app route (see [HelpRoutes]).
 */

/** App nav routes used by help-article action buttons. Mirrors ui/AppRoot.kt. */
object HelpRoutes {
    const val HOME = "home"
    const val PEOPLE = "people"
    const val MEASUREMENTS = "measurements"
    const val LABS = "labs"
    const val SCREENING = "screening"
    const val DOCUMENTS = "documents"
    const val INBOX = "inbox"
    const val SUPPLEMENTS = "supplements"
    const val NUTRITION = "nutrition"
    const val EXERCISE = "exercise"
    const val SLEEP = "sleep"
    const val CYCLE = "cycle"
    const val CALENDAR = "calendar"
    const val REMINDERS = "reminders"
    const val SETTINGS = "settings"
    const val SETTINGS_EMAIL_IN = "settings?panel=email-in"
    const val API_KEYS = "api-keys"
    const val AI_ASSISTANTS = "ai-assistants"
    const val CONNECTIONS = "connections"
    const val INTEGRATIONS = "integrations"
    const val IMPORT_DATA = "import-data"
    const val YOUR_DATA = "your-data"
    const val PLAN = "plan"
    const val SUPPORT = "support"
    const val USERS = "users"
    const val HISTORY = "history"
    const val CARE_TEAM = "careteam"
    const val INSURANCE = "insurance"
    const val GENETICS = "genetics"
    const val TREATMENTS = "treatments"
    const val NEWBORN = "newborn"
    const val DATA_QUALITY = "dataquality"
    const val YEAR_REVIEW = "yearreview"
    const val HUBS = "hubs"
}

enum class CalloutKind { TIP, NOTE, WARNING }

/** Where on the support matrix a feature stands, per surface. */
enum class Support { YES, PARTIAL, PLANNED, NO }

data class MatrixRow(
    val name: String,
    val web: Support,
    val android: Support,
    val ios: Support,
    val notes: String,
)

/** A single renderable block in an article body. */
sealed interface Block {
    data class Para(val text: String) : Block
    data class Heading(val text: String) : Block
    data class Bullets(val items: List<String>) : Block
    data class Steps(val items: List<String>) : Block
    data class Callout(val kind: CalloutKind, val text: String) : Block
    /** A primary ("filled") or secondary ("outline") button navigating to [route]. */
    data class Action(val label: String, val route: String, val outline: Boolean = false) : Block
    data class Matrix(val rows: List<MatrixRow>) : Block
}

data class HelpCategory(val slug: String, val title: String, val description: String)

data class HelpArticle(
    val slug: String,
    val category: String,
    val title: String,
    val summary: String,
    val keywords: List<String> = emptyList(),
    /** Primary in-app destination this article is about (a [HelpRoutes] route). Set on the
     *  articles ABOUT a flag-gated feature so [helpArticleVisible] can hide them where that
     *  feature isn't shipped. Twin: web `HelpArticle.appRoute` (shared/src/help/types.ts). */
    val appRoute: String? = null,
    val body: List<Block>,
)

/** Categories, in sidebar order — mirrors web content/index.ts. */
val HELP_CATEGORIES: List<HelpCategory> = listOf(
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
)

// --- Getting started ---------------------------------------------------------

private val gettingStarted = listOf(
    HelpArticle(
        slug = "welcome",
        category = "getting-started",
        title = "What is DossierMD?",
        summary = "Organise your medical records and family health history, with sensitive details encrypted at rest.",
        keywords = listOf("overview", "intro", "about", "what is", "privacy"),
        body = listOf(
            Block.Para(
                "DossierMD helps you organise your own and your family's health information. You can record " +
                    "conditions, medications and allergies; upload documents and scans; track vitals, lab results, " +
                    "supplements, nutrition and sleep; build a family health tree; and choose which information to share " +
                    "with a doctor. Sensitive health details are encrypted at rest and decrypted through an audited " +
                    "process when needed.",
            ),
            Block.Heading("Privacy, family history and your data"),
            Block.Bullets(
                listOf(
                    "Encryption. Your medical details are encrypted with a key unique to your family.",
                    "Family history. Track relatives and hereditary conditions, and connect with other families' trees without sharing keys.",
                    "Backup and export. Download a readable copy of your data, or use an encrypted backup for recovery.",
                ),
            ),
            Block.Action("Go to your dashboard", HelpRoutes.HOME),
        ),
    ),
    HelpArticle(
        slug = "create-account",
        category = "getting-started",
        title = "Create your account",
        summary = "Sign up on the web, verify your email, and save your recovery phrase.",
        keywords = listOf("sign up", "register", "new account", "family name", "terms", "consent", "18 or older"),
        body = listOf(
            Block.Para("Create your account and save the recovery phrase before adding your health information."),
            Block.Steps(
                listOf(
                    "Open the sign-up page in the web app and enter your email, a strong password (at least 12 characters), your name, and the country where you live.",
                    "Give your family a name. A \"family\" is your private space — even if it's just you. You can invite others later if your plan allows it.",
                    "Tick the three confirmations: \"I confirm that I am 18 or older.\", \"I agree to the Terms of Service and acknowledge the Privacy Policy.\" (the form links to both when the service provides them), and \"I explicitly consent to … storing and processing my health data to provide the record-keeping features I choose to use.\" (the form names who runs the service). Create account stays disabled until all three are ticked.",
                    "After you sign up we email you a 6-digit code (and a link). Enter the code, or open the link and enter your password, to finish creating your account. Your recovery phrase is shown after that step.",
                    "Save your recovery phrase. Write it down — with it you can reset a forgotten password without losing your records.",
                ),
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "This recovery phrase is shown once. Save it before continuing — see \"Save your recovery phrase\".",
            ),
            Block.Para("Creating an account from an invitation, or from a link to set up your own account when someone hands your record over to you, asks for the same three confirmations."),
        ),
    ),
    HelpArticle(
        slug = "save-your-recovery-phrase",
        category = "getting-started",
        title = "Save your recovery phrase",
        summary = "The 24-word phrase shown at sign-up is the key to recovering your data.",
        keywords = listOf("recovery", "mnemonic", "24 words", "lost password", "forgot password", "backup key"),
        body = listOf(
            Block.Para(
                "When you register, DossierMD shows a 24-word recovery phrase. Because your " +
                    "data is encrypted, this phrase is how you reset a forgotten password without " +
                    "losing your records when you have no other signed-in device. If you " +
                    "run your own server, it also restores your data from a backup or onto a new one.",
            ),
            Block.Bullets(
                listOf(
                    "Write it down on paper, or store it in a password manager.",
                    "Keep it somewhere only you can reach — anyone with it could restore your data.",
                    "It's shown once and never stored in a form we can read back.",
                ),
            ),
            Block.Para("If you lose the phrase while you still have access, an owner or admin can issue a replacement in Settings → Security after entering their current password. Save the new phrase securely. Replacing it invalidates the old phrase for future recovery; older backups still need the phrase they were created with."),
            Block.Callout(
                CalloutKind.NOTE,
                "A forgotten password needs another way to reach your keys: another signed-in " +
                    "device, your recovery phrase, or the 72-hour recovery where the server " +
                    "offers it. If another owner of the family holds its keys, they can share the " +
                    "records with you again after a reset. An encrypted backup requires its " +
                    "matching recovery phrase to restore.",
            ),
        ),
    ),
    HelpArticle(
        slug = "the-basics",
        category = "getting-started",
        title = "Find your way around",
        summary = "Use the dashboard and navigation, and add your first person.",
        keywords = listOf("navigation", "dashboard", "home", "first steps", "menu"),
        body = listOf(
            Block.Para(
                "Today is your home base — due doses, quick-log shortcuts, today's figures, any " +
                    "life-stage cards, and what's coming up next. The bar along the bottom takes you to " +
                    "Today (your day), Track (everything you log and follow), Records (your health record) and " +
                    "More. The + in the middle adds anything.",
            ),
            Block.Heading("Start by adding a person"),
            Block.Para(
                "Most things in DossierMD attach to a person — you, a child, or a relative. Add yourself " +
                    "first, then anyone whose health you want to track.",
            ),
            Block.Action("Go to People", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "not-medical-advice",
        category = "getting-started",
        title = "DossierMD doesn't give medical advice",
        summary = "What DossierMD is (a record-keeping tool) and what it isn't (a medical device or " +
            "a source of medical advice).",
        keywords = listOf(
            "medical advice", "diagnosis", "disclaimer", "not a medical device", "informational",
            "screening", "reference range", "emergency", "regulation",
        ),
        body = listOf(
            Block.Para(
                "DossierMD is a personal health record-keeping tool. It helps you store, organise, and " +
                    "share your own and your family's health information. It is not a medical device, and " +
                    "it does not provide medical advice, diagnosis, or treatment.",
            ),
            Block.Heading("What the numbers and labels mean"),
            Block.Para(
                "Throughout the app you'll see reference ranges, \"normal\" bands, blood-pressure and BMI " +
                    "categories, lab-result flags, screening-questionnaire scores, and hereditary-risk " +
                    "indicators. These are informational only — general guidance computed from your data and " +
                    "public reference values. They can be wrong for your situation, your lab may use different " +
                    "ranges, and they are not a diagnosis.",
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "Always consult a qualified healthcare professional for any medical decision, and never " +
                    "disregard or delay professional advice because of something you saw here. In an " +
                    "emergency, contact your local emergency number.",
            ),
            Block.Heading("Screening questionnaires"),
            Block.Para(
                "Tools like PHQ-9 or GAD-7 are screening aids, not diagnostic tests. A score is a starting " +
                    "point for a conversation with a professional — nothing more.",
            ),
            Block.Para(
                "You'll be asked to acknowledge this once when you first sign in, and you'll see short " +
                    "reminders next to interpretive figures across the app.",
            ),
        ),
    ),
    // Twin: shared/src/help/content/getting-started.tsx ↔ iOS Help/HelpContent.swift — identical voice article copy.
    HelpArticle(
        slug = "voice-logging",
        category = "getting-started",
        title = "Log by voice",
        summary = "Say what to log — a dose, a reading, your mood, a meal or a workout — then check it and confirm.",
        keywords = listOf("voice", "speak", "microphone", "mic", "dictate", "hands-free", "say"),
        body = listOf(
            Block.Para("Use the microphone and say what happened. DossierMD turns it into a card for you to check. Nothing is saved until you tap Confirm & log. In the browser, the button is called Confirm & save."),
            Block.Para("On Android and iOS, press and hold + to start talking straight away."),
            Block.Heading("What you can say"),
            Block.Bullets(
                listOf(
                    "Medications and supplements — \"I took my vitamin D\".",
                    "Readings — \"weight is 82 kilos\", \"blood pressure 120 over 80\", \"glucose 5.6\" — and " +
                        "your own custom series by name, like \"energy 7\".",
                    "Water, sleep and doses — \"drank two glasses of water\", \"slept from 11pm to 6:30am\", " +
                        "\"8 units of NovoRapid\".",
                    "Mood and journal — \"mood 4\", \"I feel anxious\".",
                    "Symptoms — \"migraine 7 out of 10\", \"I have a headache\".",
                    "Food — \"had two eggs on toast for breakfast\".",
                    "Exercise — \"ran 5 km in 28 minutes\", \"30 minutes of yoga\".",
                ),
            ),
            Block.Heading("When, who, and several at once"),
            Block.Bullets(
                listOf(
                    "Say when: \"yesterday\", \"this morning\" or \"at 7:30 pm\" — up to 30 days back.",
                    "Say who: \"Emma's temperature is 38.5\" logs it for Emma.",
                    "Say several things at once — \"took my vitamin D and magnesium\" — and each becomes its own " +
                        "row. Untick any you don't want.",
                ),
            ),
            Block.Heading("Check it before it's saved"),
            Block.Para("Each row shows what will be saved, for whom and when. If a word was misheard, fix it under What I heard (Heard on phones) and choose Re-read, or change the type, the measurement, the person, the time or any value. A reading that looks unusual asks you to confirm it first (Save anyway in the browser), and after saving you can choose Undo. A mood or note added to your journal isn't undone this way — edit it on the Journal page."),
            Block.Callout(CalloutKind.NOTE, "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection. Offline, log from the page itself. In the browser, recording stops when you pause. You can always type instead."),
        ),
    ),
    HelpArticle(
        slug = "voice-capture",
        category = "getting-started",
        title = "Voice capture",
        summary = "What it can log and how to correct it.",
        keywords = listOf(
            "voice", "microphone", "mic", "speak", "dictation", "speech", "log by voice",
            "review", "misheard", "transcript",
        ),
        body = listOf(
            Block.Para(
                "Tap the microphone to log something by speaking instead of typing — \"I took my " +
                    "vitamin D\", \"weight is 82 kilos\", \"slept 7 hours\". A type-instead field is " +
                    "always there too, for when speech isn't available or you'd rather not talk out loud.",
            ),
            Block.Para("On Android and iOS, press and hold + to start talking straight away."),
            Block.Heading("What it can log"),
            Block.Bullets(
                listOf(
                    "A supplement or medication dose",
                    "A measurement, such as weight, blood pressure or a glucose reading",
                    "Water",
                    "Sleep",
                    "A one-off dose you're not tracking as a regular supplement",
                    "Mood and journal",
                    "Symptoms",
                    "Food",
                    "Exercise",
                ),
            ),
            Block.Heading("Nothing saves until you confirm"),
            Block.Para(
                "After you speak, a review card shows what was heard and who it's for. Check the " +
                    "fields, edit anything that's wrong, then confirm to save it to that person's " +
                    "record — or dismiss the card and nothing is written.",
            ),
            Block.Heading("If it misheard you"),
            Block.Para(
                "Edit the fields directly on the review card, or tap Start over and try again — by " +
                    "voice, or by typing it instead.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection.",
            ),
        ),
    ),
)

// --- People & tree -----------------------------------------------------------

private val peopleTree = listOf(
    // ↔ shared help people-tree.tsx / iOS HelpContent.swift: own-account-move-out.
    HelpArticle(
        slug = "own-account-move-out",
        category = "people-tree",
        title = "Moving to your own family",
        summary = "Take a copy of your record into your own family and choose what stays behind.",
        keywords = listOf("move out", "graduation", "own account", "connection", "retention"),
        body = listOf(
            Block.Para("A person with a login moves themselves out. An owner or admin cannot move out another login's person. For a managed person without a login, send a hand-their-record-over invitation; the recipient confirms the code sent to their email and sets up their own account. You send them the link yourself, because it holds the key to their record and no email contains it. A link can't move a journal or anything else kept private."),
            Block.Para("Choose Full copy, Placeholder, or Placeholder with hereditary history for what stays behind. Their private journal travels with them and is sealed in the old family. Save the new family's recovery phrase when it is shown once to the person leaving."),
            Block.Heading("Staying connected"),
            Block.Para("Both flows offer Send a connection request, on by default. The other family must accept the request and confirm the person before sharing starts. A suggestion does not confirm anyone. Review pending requests and person links on Connections."),
        ),
    ),
    HelpArticle(
        slug = "add-a-person",
        category = "people-tree",
        title = "Add a person",
        summary = "Add yourself and relatives, and relate each new person to anyone already in your family.",
        keywords = listOf("add", "person", "relative", "member", "new person", "family member", "father", "mother"),
        body = listOf(
            Block.Para(
                "Almost everything in DossierMD attaches to a person — you, a child, or a relative. Add " +
                    "yourself first, then anyone whose health or family history you want to track. A relative does " +
                    "not need an account; you can record their conditions, medications and allergies on their behalf.",
            ),
            Block.Heading("Relate them to anyone"),
            Block.Para(
                "When you add someone, you say how they relate to a member you already have — and it does not " +
                    "have to be you. The dialog reads \"[relation] of [member]\", so you can add a Father of your " +
                    "partner just as easily as a parent of your own. The person and the relationship edge are created together.",
            ),
            Block.Heading("Gendered terms pre-fill sex"),
            Block.Para(
                "Choosing a gendered term sets the person's sex at birth for you — Father fills in male, Sister " +
                    "fills in female, and so on. It is just a starting guess, so you can change it before saving.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Only parent, sibling and partner are real connections in the tree. You express indirect " +
                    "relations by relating to the right person: a grandmother is the \"Mother of one of your parents\", " +
                    "and an aunt is the \"Sister of a parent\". Add the in-between person first if they are not there yet.",
            ),
            Block.Action("Go to People and tree", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "family-tree",
        category = "people-tree",
        title = "Your family tree",
        summary = "View your relatives as a graph or an accessible list, labelled by their relationship to you.",
        keywords = listOf("tree", "family tree", "graph", "diagram", "generations", "kinship", "relatives", "view"),
        body = listOf(
            Block.Para(
                "On the People and tree page, the Tree tab opens by default. It shows everyone you have added " +
                    "and how they connect.",
            ),
            Block.Heading("Two ways to look"),
            Block.Bullets(
                listOf(
                    "Graph. A classic family-tree diagram. Partners sit side by side with a marriage line, and their children descend from the couple to the next row.",
                    "List. An accessible view grouped by how closely each person is related to you — handy with a screen reader or on a small screen.",
                ),
            ),
            Block.Heading("Labelled by relationship"),
            Block.Para(
                "Each node is labelled by its derived kinship to you — Father, Daughter, Grandfather, Aunt, " +
                    "even Father-in-law — worked out from the connections you have drawn, not from a label typed at " +
                    "creation time. Half and adopted relations are reflected too.",
            ),
            Block.Para(
                "The diagram lays people out by generation, one row per level: your parents above you, " +
                    "grandparents above them, your children below. Tap any person to open their page, where their " +
                    "records, measurements, documents and relationships live.",
            ),
            Block.Action("Open your tree", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "relationships",
        category = "people-tree",
        title = "Edit relationships",
        summary = "Add, remove and refine a person's connections — including half-siblings and adopted relatives.",
        keywords = listOf(
            "relationship", "edit", "parent", "child", "sibling", "partner",
            "half-sibling", "adopted", "step", "biological",
        ),
        body = listOf(
            Block.Para(
                "Open anyone's page from the tree and find the Relationships card. It lists that person's " +
                    "connections from their point of view — Parent, Child, Partner and Sibling — and lets you add or " +
                    "remove them. This is the place to fix a connection drawn the wrong way, or to flesh out a branch later.",
            ),
            Block.Steps(
                listOf(
                    "Open a person's page from the tree or people list.",
                    "On the Relationships card, choose Parent, Child, Partner or Sibling and pick the other person.",
                    "Save — the tree updates immediately for everyone in your family.",
                ),
            ),
            Block.Heading("Half-siblings"),
            Block.Para(
                "When you add a sibling, a \"share parents\" option is on by default, which puts them under the " +
                    "same parents as a full sibling. Turn it off to record a half-sibling instead — they share only " +
                    "one parent, and the tree labels them accordingly.",
            ),
            Block.Heading("Adopted and step relatives"),
            Block.Para(
                "A parent or sibling edge has a \"Biological relative\" toggle (on by default). Turn it off for " +
                    "an adopted or step relationship: the person still appears in the tree and is shown as \"Adopted …\", " +
                    "but no hereditary risk travels along that link.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "These choices change hereditary reach. Full blood relatives carry condition risk between them; " +
                    "half-relatives count as blood but share fewer ancestors, and non-biological relatives carry none. " +
                    "That is what keeps your family history accurate.",
            ),
            Block.Action("Open family history", HelpRoutes.HISTORY, outline = true),
        ),
    ),
    HelpArticle(
        slug = "managed-vs-login",
        category = "people-tree",
        title = "Managed people vs. logins",
        summary = "Most relatives are managed by you; invite one to claim their own profile when they want an account.",
        keywords = listOf("managed", "login", "invite", "claim", "child", "grandparent", "account", "user", "carer"),
        body = listOf(
            Block.Para(
                "People in your family come in two kinds. Knowing the difference helps you decide who needs an " +
                    "account and who you simply track.",
            ),
            Block.Heading("Managed people"),
            Block.Para(
                "A managed person has no login — a young child, a grandparent, or any relative you record on " +
                    "behalf of. You add them, fill in their history, and manage everything for them. Most people in a " +
                    "tree are managed, and that is completely fine; they never need to sign in.",
            ),
            Block.Heading("People with a login"),
            Block.Para(
                "Someone with a login signs in and sees the family themselves. If a managed relative later wants " +
                    "their own account, you can invite them to claim their exact profile. When they accept, the person " +
                    "you already created becomes theirs — so every measurement, record and document you logged for them " +
                    "carries straight over, with nothing re-entered. Logins are for adults: if their recorded date " +
                    "or year of birth shows they're under 18, you can invite them once they turn 18.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "One account belongs to exactly one family. An invited relative joins your family as their only " +
                    "one, rather than juggling several. To link two separate households' trees instead, see " +
                    "\"Connect with another family\".",
            ),
            Block.Action("Manage your people", HelpRoutes.PEOPLE),
        ),
    ),
)

// --- Records & documents -----------------------------------------------------

private val recordsDocuments = listOf(
    HelpArticle(
        slug = "understand-record", category = "records-documents",
        title = "Understand a record and its evidence",
        summary = "Choose source passages, review evidence, and understand the limits of saved explanations.",
        keywords = listOf("explanation", "understand", "evidence", "context", "basic", "offline"),
        body = listOf(
            Block.Para("When your operator makes this feature available, choose Understand this record from a medical record, document, lab panel, medication, or supplement. All medical-record types are supported, including older medication and lab-result entries. Check the person, title, and recorded date before reading."),
            Block.Para("Start with Using this record. Choose specific parts reveals the source fields or passages; keep at least one primary passage selected. Add related records offers dated records for the same person with the reason they are suggested. Nothing is included automatically. You can change the selection and request a new result while the previous saved result remains labelled separately."),
            Block.Para("A generated explanation starts with What this record says, followed by Terms explained, the plan recorded in the document or record, What remains unclear, and Questions to take to an appointment. Related-source connections are separate. The recorded plan describes what was documented at that time; it is not a new instruction. Definitions are reference material, not evidence that a diagnosis is true. This feature does not diagnose, recommend treatment, interpret scans, or invent instructions."),
            Block.Para("Numbered View source buttons show exact selected text with its source title and date. Show original opens the original only when you ask; closing it returns to your reading. Selected fields are not the full source. For documents, coverage limits stay visible and About this explanation holds extraction details. If a file preview cannot be read, use the extracted text or download the original. Android opens ordinary document files in the system viewer; web and iOS use their existing previews."),
            Block.Para("Compare with an earlier record lets you explicitly choose one other record for the same person. The comparison shows literal changes, unchanged details and anything that cannot be compared, with evidence from each selected side. A higher or lower number does not mean improvement or worsening. Missing values mean Not recorded in this selection. Unknown dates, different tests or units and incomplete selections can prevent a comparison; no model is needed."),
            Block.Para("Suggested appointment questions belong to a generated explanation, not to the source record. Authorised editors can save up to three existing suggestions with that explanation or remove them. Saved appointment questions includes accessible older explanations and lets you return to their evidence. Saved with this explanation means the selection is shared with people who already have access, not a private note or a calendar event."),
            Block.Para("A source marked private cannot be processed. Changing a source or access can make a saved result unavailable. Read-only family members can read authorised saved explanations, comparisons and questions but cannot create, delete or change them."),
            Block.Para("If generation is unavailable, Original text and details shows selected source fields and available product definitions without generating a summary. A failed generation is shown as a failure. The feature is disabled by default while model and human review gates remain pending. The public demo can show synthetic basic saved reads and literal comparisons only when an operator explicitly targets it; demo reads never generate and demo writes stay denied."),
            Block.Para("Native apps can retain encrypted saved explanations, comparisons and selected questions offline. Offline access cannot confirm later source or permission changes, and original document files are not saved in this vault. Saving or removing questions requires a live authorised connection. Account or family changes clear the explanation cache. The web clears its explanation query and mutation data at those boundaries, including while the reader is closed."),
            Block.Para("Encrypted backups retain explanation data. Portable archives include eligible saved explanations, literal comparisons, selected appointment questions and their citations in the offline viewer, with current-check or historical labels. Imported explanations remain historical copies; they are not newly generated or verified clinical advice. The offline viewer cannot generate, change saved questions, contact a model, or open external reference links.")
        ),
    ),
    HelpArticle(
        slug = "record-conditions",
        category = "records-documents",
        title = "Record a condition, medication, or allergy",
        summary = "Add diagnoses, prescriptions, allergies and more to any person, with dates and details.",
        keywords = listOf(
            "condition", "diagnosis", "medication", "prescription", "allergy",
            "intolerance", "record", "dose", "reaction",
        ),
        body = listOf(
            Block.Para(
                "Health records live on each person. Open someone from More › People, then add a record from " +
                    "their page. Pick the type that fits — condition or diagnosis, medication, allergy, intolerance, " +
                    "procedure, visit, immunization, or a plain note.",
            ),
            Block.Steps(
                listOf(
                    "Open the person and choose Add record.",
                    "Select a type and give it a title (e.g. \"Asthma\" or \"Amoxicillin\").",
                    "Set the date it started or occurred. Add an end date if it has resolved or a course has finished; leave it blank for something ongoing.",
                    "Fill in any type-specific details, then save.",
                ),
            ),
            Block.Heading("Type-specific details"),
            Block.Bullets(
                listOf(
                    "Medications capture dose, unit, frequency, route, prescriber, and whether to take with food.",
                    "Allergies and intolerances capture the reaction and its severity.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Not sure of the exact day? Enter your best guess and tick \"Approximate date\" — the date then " +
                    "shows with a leading ~ everywhere it appears.",
            ),
            Block.Para(
                "The title and details are encrypted; only the type and dates are stored in plain form so your " +
                    "timelines can be ordered. Mark a record private to keep it out of automated processing and sharing. " +
                    "Your own readable exports and portable archives can still include it.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Star a condition hub to keep it one tap away: starred hubs appear under Shortcuts on your " +
                    "home screen and, unless the record is marked private, in the app icon's shortcut menu.",
            ),
            Block.Action("Go to More › People", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "coded-conditions",
        category = "records-documents",
        title = "Coded conditions (ICD-10 / SNOMED)",
        summary = "Match a condition or allergy to a standard medical code — while free text always works.",
        keywords = listOf(
            "icd-10", "icd10", "snomed", "code", "coding", "taxonomy",
            "autocomplete", "standard", "vocabulary",
        ),
        body = listOf(
            Block.Para(
                "When you add a condition or allergy, the title field is an autocomplete. As you type, it " +
                    "suggests standard medical terms and tags each one with the code it would apply under your " +
                    "family's preferred taxonomy — ICD-10 or SNOMED CT.",
            ),
            Block.Heading("How coding gets applied"),
            Block.Bullets(
                listOf(
                    "Pick a suggestion whose name exactly matches your entry and the record is saved with that standard code attached.",
                    "The dialog confirms this live — it shows \"Coded as ICD-10/SNOMED <code>\" when a match is applied, or \"saved as free text\" otherwise.",
                    "Free text always works. If nothing fits, just type your own wording and save — coding is optional, never required.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Codes make your records conform to a recognised vocabulary for future processing and sharing, " +
                    "but the code and its description are kept just as private as the title — they're encrypted alongside it.",
            ),
            Block.Para(
                "Choose which standard to use (ICD-10, SNOMED, or none) in Settings. An operator can load the " +
                    "full ICD-10 and SNOMED code sets so the autocomplete searches far beyond the common terms.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "upload-documents",
        category = "records-documents",
        title = "Upload documents and scans",
        summary = "Store PDFs, images and reports encrypted at rest, filter them, and link them to conditions.",
        keywords = listOf(
            "upload", "document", "pdf", "image", "report", "scan",
            "zip", "password", "filter", "link",
        ),
        body = listOf(
            Block.Para(
                "The Documents area holds your files — lab PDFs, letters, discharge summaries, photos of " +
                    "paperwork, and more. Every file is encrypted at rest under your family's key; only basic " +
                    "metadata (filename, type, date, size) stays in plain form so lists and filters work without " +
                    "unlocking anything.",
            ),
            Block.Heading("Uploading"),
            Block.Steps(
                listOf(
                    "Choose a file, pick the person it belongs to, and set a type and date.",
                    "Save — it appears in the list immediately and can be previewed or downloaded in-app.",
                ),
            ),
            Block.Para(
                "Every file is checked for viruses before it can be opened or shared. This usually takes a " +
                    "few seconds, or a minute or two if the checker was idle. If a file doesn't pass, it's " +
                    "removed and you'll get a notification.",
            ),
            Block.Heading("Find what you need"),
            Block.Para(
                "Filter the list by person, type, or year, and link a document to a condition so the two stay " +
                    "connected — the file then shows up on that record, and the record on the file.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Upload a .zip and it unpacks into one document per file. A password-protected PDF or Office " +
                    "file is detected on upload — you're prompted for the password once, the file is decrypted and " +
                    "stored, and you never need the password again.",
            ),
            Block.Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ),
    ),
    HelpArticle(
        slug = "view-dicom",
        category = "records-documents",
        title = "View medical imaging (DICOM)",
        summary = "Browse DICOM scans with a series viewer and an advanced viewer for the full toolkit.",
        keywords = listOf(
            "dicom", "imaging", "scan", "x-ray", "ct", "mri",
            "series", "cornerstone", "viewer", "window level",
        ),
        body = listOf(
            Block.Para(
                "DossierMD can show DICOM medical images right in the app — no separate software — with files " +
                    "decrypted on the fly through the secure boundary, never sent anywhere. On the web there are two " +
                    "viewers; the Android app shows slices in a scrollable series and falls back to download for " +
                    "compressed studies.",
            ),
            Block.Heading("Series viewer (default)"),
            Block.Para(
                "The lightweight default is a scrollable image stack: drag the slider, use the arrows, or scroll " +
                    "to move through slices, with automatic window/level. It renders uncompressed images and " +
                    "browser-native JPEG instantly.",
            ),
            Block.Heading("Advanced viewer"),
            Block.Para(
                "On the web, an advanced Cornerstone3D viewer handles compressed transfer syntaxes (JPEG 2000, " +
                    "JPEG-LS and others) with left-drag window/level, right-drag zoom, middle-drag pan, and wheel to " +
                    "scroll the stack.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Some compressed or multi-frame slices the lightweight viewer can't draw will offer download " +
                    "instead — open the advanced viewer on the web, or download and use a desktop DICOM tool.",
            ),
            Block.Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ),
    ),
    HelpArticle(
        slug = "document-collections",
        category = "records-documents",
        title = "Scan studies and collections",
        summary = "Upload a whole folder or zip of DICOM slices as one collection and browse the series together.",
        keywords = listOf(
            "collection", "folder", "study", "series", "dicom",
            "slices", "zip", "scan study", "group",
        ),
        body = listOf(
            Block.Para(
                "A scan study is often dozens or hundreds of DICOM slices that belong together. A collection " +
                    "keeps them grouped as one item instead of flooding your document list with loose files.",
            ),
            Block.Heading("Create a collection"),
            Block.Steps(
                listOf(
                    "On the Documents page, choose to upload a collection.",
                    "Pick a folder (the picker sends every file inside) or a single .zip — the zip is unpacked into the same collection.",
                    "Name it, choose the person, and upload. Every file is encrypted at rest like any other.",
                ),
            ),
            Block.Heading("Browsing"),
            Block.Para(
                "Collections appear as cards in Documents (with a file count and total size), separate from " +
                    "loose files. Open a card to step through its slices in order, and use the DICOM viewers to read " +
                    "the study.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Removing a collection never destroys the files — you can delete the slices too, or just ungroup " +
                    "them back into loose documents.",
            ),
            Block.Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ),
    ),
    HelpArticle(
        slug = "genetics",
        category = "records-documents",
        title = "Record genetic test results",
        summary = "Record gene variants, classifications and zygosity, with processing excluded by default.",
        keywords = listOf(
            "genetics", "gene", "variant", "dna", "brca", "pathogenic",
            "zygosity", "carrier", "genetic",
        ),
        appRoute = HelpRoutes.GENETICS,
        body = listOf(
            Block.Para(
                "The Genetics page records variant-level results from a clinical panel or a consumer " +
                    "test — gene, variant notation, zygosity, the lab's classification (e.g. " +
                    "\"pathogenic\"), and the associated condition. It's person-scoped: pick the " +
                    "person first with the top-bar switcher.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Genetic results can reveal sensitive information about you and your blood relatives. They are " +
                    "encrypted on the server and excluded from processing by default. Structured genetic variants are not " +
                    "included in the assistant, family-history sharing or shared physician reports. They are included in " +
                    "encrypted backups and your own portable archive; the portable archive is decrypted, so store it " +
                    "securely.",
            ),
            Block.Para(
                "A classification reflects a lab's interpretation at the time of testing and can " +
                    "change over time — discuss any result with a clinician or genetic counsellor.",
            ),
            Block.Action("Go to Genetics", HelpRoutes.GENETICS),
        ),
    ),
    // TWIN: shared/src/help/content/records-documents.tsx (email-in) ↔ iOS Help/HelpContent.swift,
    // pinned block for block by web/src/pages/helpDeletionCopy.test.tsx. Each app names the
    // lab-results review its own way: Android after its Review extracted readings row, iOS Extract.
    HelpArticle(
        slug = "email-in",
        category = "records-documents",
        title = "Forward emails into DossierMD",
        summary = "Send results, letters and appointment emails to your own address, then file them from your Inbox.",
        keywords = listOf(
            "email", "forward", "forwarding", "inbox", "email in", "appointment",
            "results", "letter", "ics", "gmail", "outlook", "auto-forward", "private",
        ),
        appRoute = HelpRoutes.INBOX,
        body = listOf(
            Block.Para(
                "Email in gives your login its own private address. Anything you forward to it waits in " +
                    "your Inbox until you file it — nothing is added to anyone's record until you say so.",
            ),
            Block.Heading("Turn it on"),
            // TWIN: shared/src/help/content/records-documents.tsx ↔ iOS Help/HelpContent.swift (email-in).
            Block.Para("Turn on Email-in to get your forwarding address, then add the address you will forward from."),
            Block.Steps(
                listOf(
                    "Open Settings → Email in, or the empty Inbox.",
                    "Review the current email-processing policy, including where emails are processed and how long the provider keeps them.",
                    "Choose Agree and turn on Email-in, or Not now to leave setup without changing anything.",
                    "Copy your new forwarding address and update any forwarding rules to use it.",
                    "Under Trusted senders, add and confirm the addresses you will forward from. Your verified sign-in email needs no additional link.",
                ),
            ),
            Block.Action("Settings → Email in", HelpRoutes.SETTINGS_EMAIL_IN),
            Block.Para("Check your sender address for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval."),
            Block.Para("Emails from this confirmed address can be processed automatically when sender checks pass."),
            Block.Para("You chose to accept this sender. Emails can be processed automatically when sender checks pass."),
            Block.Para("If Settings shows this warning, follow it: This server doesn't check attachments for viruses. Only open files you were expecting."),
            Block.Heading("Forward something"),
            Block.Para(
                "Forward the email as you normally would. From a confirmed or accepted sender it can be processed automatically when sender checks pass: " +
                    "we keep the email and its real attachments, drop logos and tracking images, suggest who " +
                    "it's about, and look for appointments (including calendar invites). Anything from an " +
                    "address you haven't trusted waits, unopened, under From an unknown sender until you " +
                    "accept it.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Most mail apps can forward automatically with a rule — for example, every message from " +
                    "your lab's portal. Look for Rules, Filters or Forwarding in your mail settings. Some " +
                    "providers first send a confirmation code to the forwarding address: it arrives in your " +
                    "Inbox under From an unknown sender, with the code in its subject.",
            ),
            // TWIN: shared/src/help/content/records-documents.tsx ↔ iOS Help/HelpContent.swift (email-in).
            Block.Para(
                "Files that can run code — such as programs, scripts, shortcuts, disk images, macro-enabled Office " +
                    "files and web pages — are blocked and never kept.",
            ),
            Block.Heading("File it"),
            Block.Para(
                "Open the email in your Inbox, check the person, choose which attachments to keep and what " +
                    "to do with any appointment, then choose File. The email and each attachment you keep are " +
                    "saved as separate documents, each with the type you chose, and any lab values go to " +
                    "the usual review. Items you don't file are deleted after 30 days; the original always stays in your " +
                    "mailbox. You can also add an appointment, a new medication or a medication change from " +
                    "the same screen — it's saved when you file.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Add #private to the subject to keep an email private — we won't read it, and whatever you " +
                    "file from it is never analysed or auto-shared.",
            ),
            Block.Action("Inbox", HelpRoutes.INBOX),
        ),
    ),
    HelpArticle(
        slug = "build-your-own-hub",
        category = "records-documents",
        title = "Build your own hub",
        summary = "Arrange the readings, medications, labs and notes that matter for a condition — or a goal — on one page.",
        keywords = listOf("hub", "dashboard", "condition", "customize", "tile", "template", "layout"),
        body = listOf(
            Block.Para(HubCopy.HELP_TEMPLATES),
            Block.Para(HubCopy.HELP_BUILDER),
            Block.Steps(
                listOf(
                    "Open Condition hubs from the menu, or the Hubs section on a person's page.",
                    "Choose New hub, give it a name, and start blank or from a template. You can link it to a condition.",
                    "Open the hub and choose Customize.",
                    "Choose Add tile, pick what the tile shows, and check the live preview before adding it.",
                    "Use each tile's menu to move it up or down, change its size, or remove it, then choose Save.",
                ),
            ),
            Block.Heading("Kinds of tile"),
            Block.Bullets(
                listOf(
                    "At a glance — a number (latest, average, lowest, highest, count or % in range), a chart, adherence, a lab trend, sleep, mood, appointments or a note.",
                    "Analysis — an overlay of up to four series on one time axis, a correlation between two series, or a comparison of two periods (including before and after a medication change).",
                    "Condition panels — glucose time in range, insulin, carbs, the trigger finder, stand tests, episodes, questionnaire scores, documents, screening and medications.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Most tiles use the hub window unless marked Own window. " + HubCopy.TRIGGER_WINDOW + " " + HubCopy.STAND_WINDOW,
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Editing needs a connection. Offline, your hubs still open with the data saved on this device.",
            ),
            Block.Para(
                "Building and customising hubs may not be switched on for every account yet; viewing hubs works " +
                    "wherever condition hubs are available.",
            ),
            Block.Action("Open condition hubs", HelpRoutes.HUBS),
        ),
    ),
)

// --- Measurements & labs -----------------------------------------------------

private val measurementsLabs = listOf(
    HelpArticle(
        slug = "track-measurements",
        category = "measurements-labs",
        title = "Track a measurement over time",
        summary = "Log vitals like weight, blood pressure or glucose on a person and watch them trend.",
        keywords = listOf(
            "measurement", "vitals", "weight", "blood pressure", "glucose",
            "height", "bmi", "time series", "reading",
        ),
        body = listOf(
            Block.Para(
                "Measurements are your own readings over time — weight, height, blood pressure, blood glucose, " +
                    "temperature and more. Each one belongs to a person, so you can keep a separate history for " +
                    "everyone in your family.",
            ),
            Block.Heading("Log a reading"),
            Block.Steps(
                listOf(
                    "Open a person from People and find the Measurements card.",
                    "Tap Log measurement, pick the metric (weight, blood pressure, glucose…), enter the value and its unit, and choose the date. For blood pressure you enter both the systolic and diastolic numbers.",
                    "Save. The new reading is added to that metric's series and the chart updates.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Only the date, metric type and unit are stored in the clear so a series can be ordered and " +
                    "filtered. The actual values are encrypted with your family's key.",
            ),
            Block.Heading("Reading the card"),
            Block.Para(
                "The metric dropdown opens to whichever metric has the most recent reading, with the latest " +
                    "value shown beside it. Switch metrics to chart a different series. If you have both a recent " +
                    "weight and height, the card also shows an estimated BMI. Expand Recent readings to see or delete " +
                    "individual entries.",
            ),
            Block.Action("Go to People", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "measurement-charts",
        category = "measurements-labs",
        title = "Reading charts and trends",
        summary = "How the trend chart works, including touch details and paired blood-pressure lines.",
        keywords = listOf("chart", "trend", "graph", "tooltip", "systolic", "diastolic", "plot"),
        body = listOf(
            Block.Para(
                "Every metric with data draws a simple line chart on the person's Measurements card, plotting " +
                    "each reading by date so you can see the direction of travel at a glance.",
            ),
            Block.Heading("Touch for details"),
            Block.Para(
                "Touch and drag along the chart and the nearest point lights up with its exact value and date. " +
                    "This makes it easy to read off a specific entry without expanding the list below.",
            ),
            Block.Heading("Blood pressure"),
            Block.Para(
                "Blood pressure is a paired reading, so its chart draws two lines at once — systolic and " +
                    "diastolic — over the same dates. Both points are shown together when you touch the chart, so you " +
                    "can see how the pair moves over time.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "The value axis scales to your readings, so even small changes are visible. In Measurements, when " +
                    "fewer than 5 readings are in view, the chart spans the whole window you picked instead of " +
                    "stretching them to fill it, so a single reading shows where it sits in time. Use the metric " +
                    "dropdown above the chart to switch which series is plotted.",
            ),
            Block.Action("Open a person", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "lab-results",
        category = "measurements-labs",
        title = "Record lab and test results",
        summary = "Enter lab panels with reference ranges and abnormal flags, and trend an analyte over time.",
        keywords = listOf(
            "lab", "labs", "test results", "panel", "analyte", "reference range",
            "abnormal", "flag", "hba1c", "lipid", "blood count", "loinc",
        ),
        body = listOf(
            Block.Para(
                "Lab results are the clinician-reported side of your data — values from a lab or doctor — as " +
                    "distinct from the vitals you track yourself. They arrive in panels: a test event on a date, like " +
                    "a one-off HbA1c, a lipid panel or a full blood count. The Lab results screen (under Records) " +
                    "lists everyone's panels — filter by person or panel type, or show only panels with abnormal flags.",
            ),
            Block.Heading("Panels and analytes"),
            // TWIN: shared/src/help/content/measurements-labs.tsx ↔ iOS Help/HelpContent.swift
            // (lab-results: no promise of automatic critical flags).
            Block.Para(
                "A panel groups one or more analytes (the individual things measured). Each analyte carries its " +
                    "value and unit, a reference range, and a flag: low or high when the value falls outside that " +
                    "result's own range, or the flag printed on the report, such as critical, when you record it.",
            ),
            Block.Heading("Add a panel"),
            Block.Steps(
                listOf(
                    "On the Lab results screen pick a person and tap Add lab panel (or use the Lab results section on a person's page).",
                    "Pick a panel template. The built-in catalog pre-fills the usual analytes with their canonical units and suggested adult reference ranges. Change each range to match the report; a range you leave unchanged is labelled suggested.",
                    "Set the collection date and fill in each value (the flag previews live). If the report marks a result, for example as critical, choose that under Flag on the report. Optionally link the panel to its source document.",
                ),
            ),
            Block.Heading("Trend one analyte"),
            Block.Para(
                "With a person selected, pick a single analyte and chart it across panels, so you can watch one value " +
                    "— say HbA1c — move across many test dates. Panel names, notes and each result's details are " +
                    "encrypted; only the analyte name, date and source stay in the clear so trends can be assembled.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Use lab panels for results handed to you by a lab; use measurements for readings you take at home.",
            ),
            Block.Action("Open lab results", HelpRoutes.LABS),
        ),
    ),
    HelpArticle(
        slug = "episodes",
        category = "measurements-labs",
        title = "Log episodes, flares and bouts of illness",
        summary = "Track bounded events — a migraine attack, an asthma flare, a dose of flu — with duration and severity.",
        keywords = listOf(
            "episode", "flare", "attack", "migraine", "seizure", "hypo", "asthma", "severity",
            "flu", "cold", "illness", "infection", "stomach bug",
        ),
        body = listOf(
            Block.Para(
                "Measurements are points and records are diagnoses; an episode is a bounded event — " +
                    "\"started 14:00, lasted 3 hours, severity 7, resolved\". Use the Episodes screen " +
                    "(under Track) for migraine attacks, asthma flares, IBD flares, seizures, hypos " +
                    "and panic attacks — and equally for one-off bouts of ordinary illness: a week of " +
                    "flu, a stomach bug, a UTI. Or any kind you type yourself.",
            ),
            Block.Heading("Log an episode"),
            Block.Steps(
                listOf(
                    "On Episodes, tap Log episode and pick (or type) the kind.",
                    "Set when it started and how long it lasted — or tick Still ongoing and end it later with one tap.",
                    "Optionally rate the severity 0–10 and add a note (what happened, what helped).",
                ),
            ),
            Block.Heading("What you get back"),
            Block.Para(
                "A severity-over-time chart and a monthly frequency view per kind — the numbers a " +
                    "clinician asks for. Episodes also appear on your Medical history timeline, so a " +
                    "week of flu sits in the dated record alongside visits and tests. Everything about " +
                    "an episode — including what kind it was — is encrypted; only the timing is stored " +
                    "in the clear so lists stay fast.",
            ),
            Block.Action("Open episodes", "episodes"),
        ),
    ),
    HelpArticle(
        slug = "custom-metrics",
        category = "measurements-labs",
        title = "Custom metrics and glucose analytics",
        summary = "Track anything by name with a custom metric, and read Libre-style glucose analytics.",
        keywords = listOf(
            "custom metric", "other", "glucose", "cgm", "libre", "time in range",
            "gmi", "a1c", "units", "mmol",
        ),
        body = listOf(
            Block.Para("If the metric you want isn't in the standard list, you can track anything by name."),
            Block.Heading("Log a custom metric"),
            Block.Steps(
                listOf(
                    "On the Measurements card, tap Log measurement and choose Other as the metric.",
                    "Give it a name (for example \"Peak flow\" or \"Ketones\") and a unit, then enter the value.",
                    "Reuse the exact same name next time and the readings group into one series with its own chart, just like a built-in metric.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Keep the name and unit consistent across readings so they trend together rather than splitting " +
                    "into separate series.",
            ),
            Block.Heading("Glucose analytics"),
            Block.Para(
                "When a person has blood-glucose readings, an extra Glucose analytics card appears on their " +
                    "page. It computes Libre-style figures over a window you choose (7, 14, 30 or 90 days): a Time in " +
                    "Ranges breakdown, average glucose, GMI (an estimated A1c) and glucose variability. It works " +
                    "whether you log readings by hand or import them in bulk from a CGM.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Because readings are stored as discrete values rather than a continuous trace, the percentages " +
                    "approximate true time-in-range and are labelled accordingly.",
            ),
            Block.Action("Connect a data source", HelpRoutes.INTEGRATIONS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "measurements-page-ranges",
        category = "measurements-labs",
        title = "The Measurements page & reference ranges",
        summary = "Chart any metric in one place, and choose your own reference range (glucose, BMI, heart rate…) — we only suggest one.",
        keywords = listOf(
            "measurements page", "reference range", "normal range", "target", "glucose range",
            "bmi range", "heart rate range", "band", "threshold", "edit range", "suggested range", "choose a range", "your range",
        ),
        body = listOf(
            Block.Para(
                "The Measurements screen is the one place to review a person's vitals: pick a person and a metric, " +
                    "chart the series with the 7D / 14D / 30D / 90D / 1Y / All / Custom selector, and see recent " +
                    "readings — without hopping between profile cards. The Measurements card on a person's page is a " +
                    "compact summary that links here with Open.",
            ),
            Block.Heading("Choosing a window"),
            Block.Para(
                "When you open a metric, the window widens if needed to the narrowest one that holds its latest " +
                    "reading, so an older reading is never hidden behind an empty chart. Once you pick a window " +
                    "yourself, switching metrics keeps it. If your latest reading is older than the window you pick, " +
                    "the chart says when it was and offers a button that widens the window to include it.",
            ),
            Block.Para(
                "For most metrics the analytics show only what the readings can support: one reading gets no " +
                    "statistics, 2–4 readings get the key figures (such as latest, average and range), and the " +
                    "median, spread and patterns appear once the window holds 5 readings — or 5 days, for daily " +
                    "totals such as steps.",
            ),
            Block.Heading("Your range"),
            Block.Para(
                "A reading is only compared with a range you chose. Until you choose one, a metric shows no shaded band " +
                    "and no \"within / above / below\" label — it says \"No reference range\". A few fixed checks " +
                    "still run beside it: blood pressure categories, glucose time in range, and prompts for a very " +
                    "high or very low reading. The app can suggest a " +
                    "general adult reference (for example BMI 18.5–24.9, heart rate 60–100 bpm, blood glucose " +
                    "3.9–7.8 mmol/L), or one based on a condition in the person's record, but it never applies it " +
                    "for you. Metrics without a broadly-applicable range (like weight or steps) have no suggestion.",
            ),
            Block.Heading("Choose or edit a range"),
            Block.Para(
                "Use the range your clinician gave you if you have one. The suggestion is general information, not " +
                    "medical advice. Once you have a range, readings are labelled \"Within your range\", " +
                    "\"Above your range\" or \"Below your range\".",
            ),
            Block.Steps(
                listOf(
                    "Open Measurements, choose the person and the metric, then tap Choose a range where the app has " +
                        "a suggestion for it, or Edit range (weight and custom metrics only have Edit range).",
                    "Tap Use suggested range to accept the suggestion, or enter your own Low and High (and " +
                        "optionally a Target line). Leave a field blank for no limit on that side.",
                    "Save. The chart shades your range straight away and marks it \"your range\". To go back to no " +
                        "range, open the editor, tap Remove my range, and confirm (Keep it cancels).",
                ),
            ),
            Block.Para(
                "With only a Low or only a High, a reading can be Above or Below but never Within. Use suggested range " +
                    "only fills the sides you haven't set — anything you saved, including a target line, stays — and it " +
                    "ignores edits you haven't saved yet. When you already have a saved bound, the fields you left " +
                    "blank stay blank until you use it. Choosing, editing and removing a range need permission to " +
                    "edit this person's data.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Ranges are your own choice, not a diagnosis, and are set per person. They're stored as plain " +
                    "thresholds (not personal health data), so they aren't encrypted the way your readings are — and " +
                    "they ride along in your portable archive.",
            ),
            Block.Action("Open Measurements", HelpRoutes.MEASUREMENTS),
        ),
    ),
    HelpArticle(
        slug = "reading-a-correlation",
        category = "measurements-labs",
        title = "Reading a correlation",
        summary = "What a correlation tile shows, what it can't, and why it sometimes says there isn't enough data yet.",
        keywords = listOf("correlation", "link", "pattern", "r", "association", "hub", "analysis"),
        body = listOf(
            Block.Para(
                "A correlation tile pairs two of your series day by day — for example hours of sleep and mood — " +
                    "and shows how closely they move together.",
            ),
            Block.Bullets(
                listOf(
                    "Each dot is one day with a value for both series. A measurement's day value is its average for that day; totals like steps use the day's total.",
                    "r runs from −1 to 1. Near 0 means no consistent pattern; closer to 1 or −1 means the two move together more consistently, in the same or opposite direction.",
                    "The 95% range around r shows how sure the estimate is. When that range includes 0 the tile says \"No clear link\" — the pattern could easily be chance.",
                    "\"Pair each day with the next day\" compares one day's first series with the next day's second series.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "An association, not a cause. Two things moving together doesn't mean one causes the other — something " +
                    "else may drive both. Talk to your clinician before changing anything.",
            ),
            Block.Para(
                "The tile needs at least 14 days that have both values. Until then it shows how many days it has so far.",
            ),
            Block.Para(
                "Days are counted in your time zone when your data allows it, otherwise in UTC — the tile says which.",
            ),
        ),
    ),
)

// --- Supplements -------------------------------------------------------------

private val supplements = listOf(
    HelpArticle(
        slug = "build-stack",
        category = "supplements",
        title = "Build your supplement stack",
        summary = "Add the vitamins and supplements you take, with dose, schedule, dose times and optional reminders.",
        keywords = listOf(
            "supplement", "stack", "vitamin", "add", "dose", "frequency", "schedule",
            "specific days", "cycle", "dose times", "catalog", "custom", "with food", "regimen",
        ),
        body = listOf(
            Block.Para(
                "Your stack is the list of vitamins, minerals and supplements you take regularly. Building it " +
                    "lets you log doses, get reminders, and review how consistent you've been over time. Names and " +
                    "doses are encrypted, like the rest of your health data.",
            ),
            Block.Heading("Adding one"),
            Block.Steps(
                listOf(
                    "On the Supplements page, open Add supplement. Either Search the catalog of common supplements (which pre-fills the name, dose and form) or use the Custom tab to type your own.",
                    "Set the dose and unit (mg, IU, mcg, …), then choose how often you take it: Every day, Specific days (for example Monday, Wednesday and Friday, or every other week), Every few days, Monthly (on a day from 1 to 28), an On/off cycle (for example 21 days on, 7 off), or As needed.",
                    "Under Times, add one row per dose — up to 12 a day. Each row has a clock time and an optional label such as With breakfast or At bedtime; picking a label fills in a typical time you can change. Quick picks set common patterns (Once a day, Twice a day, With meals, …), and Every few hours… spaces doses evenly between two times.",
                    "Choose a food relationship under \"Food\" — with food, on an empty stomach, before food, after food, or with water.",
                    "Optionally turn on Remind me at these times. The summary line under the schedule (for example \"Mon, Wed, Fri · 08:00\") shows what you've set before you save it to your stack.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Tick \"Save to my supplements for next time\" on the Custom tab to keep a supplement in your " +
                    "personal catalog, so adding it again later is one tap.",
            ),
            Block.Para(
                "Tracking for someone else? If your family has more than one person, use the person selector at " +
                    "the top of the page to switch whose stack you're editing. Open any item's menu to edit, " +
                    "deactivate (keeps the history but stops reminders; reactivating it turns them back on), or " +
                    "delete it.",
            ),
            Block.Action("Open Supplements", HelpRoutes.SUPPLEMENTS),
        ),
    ),
    HelpArticle(
        slug = "log-doses",
        category = "supplements",
        title = "Log doses and catch up",
        summary = "Tap Log dose once per dose; remove a dose from its chip; and backfill missed days with one tap.",
        keywords = listOf(
            "log", "dose", "taken", "track", "backfill", "catch up",
            "missed", "history", "undo", "remove", "supply", "refill", "running low",
        ),
        body = listOf(
            Block.Para(
                "Logging is additive: every time you take a dose, tap Log dose once. It never caps or replaces — " +
                    "three taps means three doses. Each logged dose is kept as a separate entry, whether your schedule is " +
                    "once a day or several times.",
            ),
            Block.Heading("Today"),
            Block.Bullets(
                listOf(
                    "Each dose you log today appears as a small chip showing the time it was taken. To undo one, tap the ✕ on its chip — that removes just that one dose.",
                    "The progress text (e.g. \"1/2 today\") only shows where you are against the doses your schedule expects today. It turns green and adds a check once the target is met, but it never stops you logging more. On a day your schedule skips it says Not due today. Both go by the date in the schedule's time zone — the same day its reminders use.",
                    "From anywhere in the app, + → Dose lists the medications and supplements the person you're viewing already tracks — pick one to log a dose of it.",
                    "Took it at an odd time, or want a precise timestamp? Use Earlier… to log a dose at a chosen past date and time.",
                ),
            ),
            Block.Heading("Catching up after you forgot"),
            Block.Para(
                "Open Intake history on a supplement to see a 30-day dot strip — one square per day, filled when " +
                    "a dose was logged. The strip is click-to-backfill:",
            ),
            Block.Steps(
                listOf(
                    "Tap a missed past day (an empty square) to log a dose dated to that day.",
                    "Tap a logged day (a filled square) to remove a dose from it.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Forgot to log for a few days? Just tap each missed square — one tap per day brings your record " +
                    "up to date in seconds.",
            ),
            // TWIN: shared/src/help/content/supplements.tsx "Tracking your supply" (iOS HelpContent*.swift) —
            // the same words; tests/test_regimen_help_copy.py pins the claims on all three.
            Block.Heading("Tracking your supply"),
            Block.Para(
                "When you add or edit a medication or supplement, open Track supply and turn on Track how much I " +
                    "have. Enter how many you have now and how much each dose uses. Doses you log for that item " +
                    "count against your supply, so its card shows how much is left and, for something you take on " +
                    "a schedule, roughly when it will run out.",
            ),
            Block.Bullets(
                listOf(
                    "Tap Refilled when you get more, then enter or confirm how much it added.",
                    "Tap Count… to enter exactly how many you have. A count replaces the running total.",
                    "A dose logged with a different amount, such as 250 mg when the usual dose is 500 mg, counts as half a dose. If the amount can't be read, the dose counts in full. Doses on a person's Doses card aren't linked to an item, so they don't count.",
                    "Supply history lists your counts, refills and changes to how much a dose uses, each in the unit it was recorded in. You can remove the latest count, or a refill added after it. A count entered when you changed the unit can't be removed.",
                ),
            ),
            Block.Para(
                "The card says Running low when 7 days or fewer are left or, for something you take as needed, " +
                    "when 5 doses' worth or fewer are left. You can change either number. Your doses card on Home " +
                    "also lists your items that are running low or have run out. An item you keep private gets no " +
                    "alert, but its own card still says when it's running low. Other items also get an alert in the " +
                    "notifications bell, and on Android a phone notification. The app checks for these when " +
                    "you open it, and alerts never arrive overnight.",
            ),
            Block.Action("Open your stack", HelpRoutes.SUPPLEMENTS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "supplement-reminders",
        category = "supplements",
        title = "Supplement reminders",
        summary = "One reminder per dose time, on the days your schedule says, at that clock time in the schedule's time zone.",
        keywords = listOf(
            "reminder", "notification", "remind", "calendar", "twice daily",
            "schedule", "nudge", "time", "clock time", "time zone",
        ),
        body = listOf(
            Block.Para(
                "When you turn on Remind me at these times for a supplement, DossierMD creates one recurring " +
                    "reminder per dose time, on the days your schedule says — every day, specific weekdays, every " +
                    "few days, monthly, or the \"on\" days of a cycle. A twice-daily supplement can nudge you at, " +
                    "say, 08:00 and 20:00. Every dose needs a time while reminders are on.",
            ),
            Block.Heading("Reminders arrive at their clock time"),
            Block.Para(
                "Dose times are clock times in the schedule's time zone. A new schedule takes yours — the one " +
                    "set in Settings → Profile, or your device's if you haven't set one — and keeps it: editing the " +
                    "item later, on any device or by anyone in your family, doesn't move its reminders. The " +
                    "schedule editor shows which zone the times are in. An 08:00 reminder appears around 08:00 " +
                    "there — never earlier in the day.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Reminders set up before dose schedules existed show up at the start of their day instead. Open " +
                    "the item and save it once to give them their clock time.",
            ),
            Block.Heading("Where reminders show up"),
            Block.Bullets(
                listOf(
                    "On the calendar, alongside appointments and other events.",
                    "On the Reminders tab.",
                    "In your notifications (the bell in the header), when a reminder comes due.",
                ),
            ),
            Block.Heading("Reminders and logging are decoupled"),
            Block.Para(
                "A reminder is just a prompt — it doesn't record anything by itself. Each dose you log clears " +
                    "that day's earliest reminder, so a dose you've already taken isn't reminded again. You can also mark " +
                    "a supplement reminder done straight from the calendar, which logs a dose for that day.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Changing the schedule or its times replaces the whole set of reminders, and turning reminders " +
                    "off clears them. Deactivating an item stops its reminders; reactivating it turns them back on. " +
                    "Edit the supplement to adjust them any time.",
            ),
            Block.Action("View all reminders", HelpRoutes.REMINDERS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "adherence",
        category = "supplements",
        title = "Adherence review",
        summary = "A 30-day, schedule-aware percentage shows how consistently you've taken each supplement.",
        keywords = listOf(
            "adherence", "consistency", "percentage", "30 days", "compliance",
            "review", "history", "twice daily", "schedule",
        ),
        body = listOf(
            Block.Para(
                "Each active supplement shows a 30-day adherence bar and percentage — how consistently you've taken " +
                    "it over the last month. The colour shifts from red to amber to green to help you review the " +
                    "proportion of scheduled doses recorded.",
            ),
            Block.Heading("How it's calculated"),
            Block.Bullets(
                listOf(
                    "It's schedule-aware: the target is the doses your schedule expects on each day. A twice-daily supplement needs two doses a day to reach 100%, not one, and days your schedule skips — the days between Monday, Wednesday and Friday doses, or the off days of a cycle — don't count against you.",
                    "A new supplement isn't penalised for days before it started — only the days it was actually active count toward the total. Days it was paused don't count either.",
                    "A dose still due today doesn't count as missed until the day is over.",
                    "A skipped dose counts as not taken, like a missed one. Your history lists it as Skipped, so you can tell the two apart.",
                    "After you change the schedule, only the days since the change count, so the percentage may go away until there is enough new history.",
                    "An as-needed supplement has no fixed target, so it shows \"As needed\" instead of a percentage.",
                    "A scheduled supplement with no dose due in the last 30 days — say a Monday-only item added on a Wednesday — shows no percentage until a dose falls due.",
                ),
            ),
            Block.Para(
                "Because the number is built from your logged doses, keeping the log current is what keeps it " +
                    "accurate — so backfill any days you missed. Turning on reminders can help you remember scheduled " +
                    "doses.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Open Intake history on a supplement to see the day-by-day strip and recent doses behind the " +
                    "percentage — and to fill in any gaps.",
            ),
            Block.Action("Review your stack", HelpRoutes.SUPPLEMENTS, outline = true),
        ),
    ),
)

// --- Nutrition & sleep -------------------------------------------------------

private val nutritionSleep = listOf(
    HelpArticle(
        slug = "food-diary",
        category = "nutrition-sleep",
        title = "Log food and track nutrition",
        summary = "Keep a day-by-day food diary grouped by meal, with a calorie ring and macro bars.",
        keywords = listOf(
            "nutrition", "food", "diary", "calories", "macros", "protein",
            "carbs", "fat", "meal", "serving", "diet",
        ),
        body = listOf(
            Block.Para(
                "The Nutrition page is a food diary. Pick a day with the date arrows, and log what you ate under " +
                    "Breakfast, Lunch, Dinner or Snacks. Everything is totalled into a per-day calorie ring and macro " +
                    "bars for protein, carbs and fat.",
            ),
            Block.Heading("Add a food"),
            Block.Steps(
                listOf(
                    "Open Nutrition and choose the day, then press Add food on a meal.",
                    "On the Search tab, type a food (e.g. banana or chicken). Results come from the built-in catalog plus any custom foods you've saved.",
                    "Pick a result, then set the amount. You can size it by number of servings or, when the food has a weight or volume, switch the unit to enter it directly (e.g. 150 g instead of 1.5 servings).",
                    "Check the calorie and macro preview, then press Add to diary.",
                ),
            ),
            Block.Heading("Custom foods"),
            Block.Para(
                "Can't find something? Use the Custom tab to enter a name and the nutrients per serving — handy " +
                    "for home cooking like \"Mum's lasagne.\" Tick Save to my foods and it will show up in search next time.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Food names and nutrients are encrypted. Only the day and meal are kept in the clear so a day " +
                    "can be assembled without unlocking your data.",
            ),
            Block.Action("Open the food diary", HelpRoutes.NUTRITION),
        ),
    ),
    HelpArticle(
        slug = "nutrition-goals",
        category = "nutrition-sleep",
        title = "Nutrition goals and macros",
        summary = "Set a daily calorie and macro target per person and watch your 14-day trend.",
        keywords = listOf(
            "goal", "target", "calories", "macros", "protein", "carbs", "fat",
            "trend", "units", "metric", "imperial",
        ),
        body = listOf(
            Block.Para(
                "A goal turns your diary into a daily target. The calorie ring fills toward it and each macro " +
                    "bar shows how close you are.",
            ),
            Block.Heading("Set a goal"),
            Block.Steps(
                listOf(
                    "On the Nutrition page, pick the person (top of the page) you want a goal for.",
                    "Press Goal and enter a daily calorie target plus protein, carbs and fat in grams, then save.",
                    "Log food as usual — the ring and bars now measure each day against that goal.",
                ),
            ),
            Block.Para(
                "Each person has their own goal, so a household member's targets never mix with yours.",
            ),
            Block.Heading("The 14-day calorie trend"),
            Block.Para(
                "Below the day view, a trend chart sums a chosen nutrient per day across the recent window (up " +
                    "to 14 days), so you can see whether you're trending toward your target rather than judging a " +
                    "single day. Switch the metric between calories, protein, carbs and fat.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Food units (metric or imperial) come from your Settings or onboarding and only change how " +
                    "serving sizes are shown and entered (g vs oz, ml vs fl oz). They are separate from your body " +
                    "units for height and weight. Calories always stay kcal and macros stay grams in both systems.",
            ),
            Block.Action("Food and nutrition units", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "estimate-food",
        category = "nutrition-sleep",
        title = "Estimate a meal from a photo or a description",
        summary = "Describe what you ate, or photograph the plate, and get a proposed set of entries to check before saving.",
        keywords = listOf(
            "estimate", "photo", "picture", "camera", "describe", "approx",
            "approximate", "ai", "guess", "meal photo",
        ),
        body = listOf(
            Block.Para(
                "You can describe a meal in a sentence to get proposed food entries to review and save. Photo " +
                    "estimates are also available when your server has a vision model configured.",
            ),
            Block.Heading("Describe what you ate"),
            Block.Steps(
                listOf(
                    "Open Nutrition, tap Add food on a meal, and choose the Estimate tab.",
                    "Type it the way you'd say it — \"two eggs, wholemeal toast and a black coffee\". Amounts help (\"200g chicken\", \"8 oz of chicken\", \"half an avocado\") but aren't required.",
                    "Tap Estimate. Each food we recognised comes back as its own line, with the numbers from our food database. Anything we couldn't match is shown as we heard it so you can fix or skip it.",
                    "Check the lines, remove anything wrong, and save. Nothing is written until you confirm.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Description estimates use a text parser to match your words against the server's food catalog. They " +
                    "require a connection to DossierMD, but no external AI service.",
            ),
            Block.Heading("Photograph the plate"),
            Block.Para(
                "If your server has been set up with a vision model, a camera button appears next to the " +
                    "description box. Take the picture and the same review step follows: proposed lines, yours to " +
                    "correct, saved only when you confirm. No camera button means this server has no vision model " +
                    "configured — the description box still works.",
            ),
            Block.Heading("Where your photo goes"),
            Block.Para(
                "Before it is stored, every photo is stripped of its hidden metadata — including the GPS coordinates " +
                    "phones attach — shrunk, and re-saved. It is then encrypted with your family's key. Authorised " +
                    "viewing, photo estimation and your own portable archive can read the photo.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "If your server is set up to use an outside AI provider for photos, we ask you first, name the " +
                    "provider, and only send the picture itself — never your name, your age, your other entries or " +
                    "anything else from your record. You can withdraw that at any time.",
            ),
            Block.Heading("Why some entries say \"Approx\""),
            Block.Para(
                "An estimated entry is marked Approx in your diary, and each day says roughly how much of its " +
                    "calories were estimated rather than measured or looked up. A barcode scan uses catalog data for a " +
                    "product; an estimate can also be uncertain about the food and portion size. These labels preserve " +
                    "that distinction in your diary and in reports that include estimated rows.",
            ),
            Block.Action("Open the food diary", HelpRoutes.NUTRITION),
        ),
    ),
    HelpArticle(
        slug = "barcode-scan",
        category = "nutrition-sleep",
        title = "Scan a barcode",
        summary = "Look up packaged food in your server's catalog by scanning or entering its barcode.",
        keywords = listOf(
            "barcode", "scan", "camera", "upc", "ean", "packaged food",
            "lookup", "android", "ml kit",
        ),
        body = listOf(
            Block.Para(
                "Scanning a packaged food's barcode prefills its name and nutrients so you can log it in a tap. " +
                    "Open Add food on the Nutrition page and use the Barcode option at the top of the Search tab.",
            ),
            Block.Heading("How it works on each device"),
            Block.Bullets(
                listOf(
                    "Android app: tap to scan with the camera — barcodes are read on-device with ML Kit and the food is looked up automatically.",
                    "iOS app: tap to scan with the camera, then review the food found in the catalog.",
                    "Web: type or paste the barcode number and press Look up. On browsers that support it, a Scan button opens the camera and reads the code for you.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Lookups read the local food database on your own server — there is no per-lookup call to an outside " +
                    "food-data provider.",
            ),
            Block.Para(
                "If a code isn't found, the catalog may not be loaded with that product yet. You can search by " +
                    "name instead, or add it once on the Custom tab. To stock the database with millions of products, " +
                    "see \"Food databases\".",
            ),
            Block.Action("Open the food diary", HelpRoutes.NUTRITION),
        ),
    ),
    HelpArticle(
        slug = "sleep-tracking",
        category = "nutrition-sleep",
        title = "Track your sleep",
        summary = "Log one entry per night and watch duration, quality and awakenings trend over time.",
        keywords = listOf(
            "sleep", "night", "bedtime", "wake", "duration", "quality", "awakenings",
            "latency", "nocturia", "insomnia", "reminder", "shift work",
        ),
        body = listOf(
            Block.Para(
                "The Sleep page keeps a nightly journal. You log one entry per night — dated by the morning you " +
                    "woke up — and the page turns it into trends.",
            ),
            Block.Heading("Log a night"),
            Block.Steps(
                listOf(
                    "Open Sleep and press Log sleep.",
                    "Set the night-of date (the morning you woke), then your bedtime and wake time — duration is worked out for you. A bedtime later than your wake time is taken as the previous evening.",
                    "Rate quality from 1 to 5, and note how many times you woke and how many times you got up to urinate (nocturia). Add a short note if you like, then save.",
                ),
            ),
            Block.Heading("Your sleep analytics"),
            Block.Para(
                "Choose a window of 7, 30 or 90 nights to see summary tiles — average duration, quality, time " +
                    "to fall asleep (latency), awakenings and nights logged — plus a trend chart you can switch " +
                    "between metrics, and an average bedtime, wake time and consistency rating.",
            ),
            Block.Heading("A nightly reminder"),
            Block.Para(
                "In \"Remind me to log sleep\", pick a time and either Every day or Specific days. The weekday " +
                    "chips suit shift work — pick only the days you want a nudge. The reminder shows up in your " +
                    "reminders and notifications, and tapping it opens the sleep logger. Use Clear reminder to stop it.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Times, ratings and your journal are encrypted. If you track sleep for another person, switch to " +
                    "them with the person picker at the top.",
            ),
            Block.Action("Open sleep tracking", HelpRoutes.SLEEP),
        ),
    ),
    HelpArticle(
        slug = "cycle-tracking",
        category = "nutrition-sleep",
        title = "Track your menstrual cycle",
        summary = "Log periods, symptoms and mood, and get next-period and fertile-window predictions from your own history.",
        keywords = listOf(
            "cycle", "menstrual", "period", "flow", "ovulation", "fertile", "fertility",
            "pms", "symptoms", "mood", "cramps", "luteal", "follicular", "reminder",
            "intimacy",
        ),
        body = listOf(
            Block.Para(
                "The Cycle page tracks periods and how you feel across the month. You log a day's flow, " +
                    "symptoms and mood, and it works out your cycle day, current phase, and a prediction of your " +
                    "next period and fertile window from your own history.",
            ),
            Block.Heading("Where intimacy logs go"),
            Block.Para(
                "Log intimacy saves to your own day's entry. To see your intimacy days, open the Intimacy page, " +
                    "or choose View intimacy history in the Log intimacy window. " +
                    "No period tracking is needed, and you can keep Cycle hidden. " +
                    "Intimacy stays out of reports and assistant answers; your own backups and portable archive keep it.",
            ),
            Block.Heading("Log a day"),
            Block.Steps(
                listOf(
                    "Open Cycle. The editor defaults to today — pick any date to log or edit it.",
                    "Set the flow (spotting, light, medium, heavy, or none), tap any symptoms (cramps, headache, bloating…) and a mood, add a note, and save. Re-saving a day updates it.",
                    "Optionally, under Fertility & temperature, record your basal body temperature, an ovulation (LH) test result, cervical mucus and whether you had sex — useful when trying to conceive or confirming ovulation.",
                ),
            ),
            Block.Heading("Predictions & insights"),
            Block.Para(
                "Once you've logged a couple of periods, the status bar shows your cycle day, phase, a next-period " +
                    "window (a range, wider when your cycles vary), and your fertile window. The calendar marks " +
                    "period, predicted-period, fertile and ovulation days, and the insights card shows your average " +
                    "cycle and period length and how regular your cycles are — with a note when cycles are irregular. " +
                    "If you log temperature, a BBT chart shows the post-ovulation rise, and Symptom patterns by phase " +
                    "surfaces tendencies like \"headaches mostly in your luteal phase\". Predictions improve as you log more.",
            ),
            Block.Heading("A daily reminder"),
            Block.Para(
                "In \"Daily reminder\", pick a time and we'll nudge you to log each day; the reminder shows in your " +
                    "reminders and clears itself once you've logged that day. Tapping it opens the cycle logger.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Your flow, symptoms, mood and notes are encrypted, and all predictions are computed on your " +
                    "device. Predictions are estimates from your history, not contraception guidance or medical " +
                    "advice; cycles vary, so check with a clinician with any concerns.",
            ),
            Block.Action("Open cycle tracking", HelpRoutes.CYCLE),
        ),
    ),
)

// --- Exercise ----------------------------------------------------------------

private val exercise = listOf(
    HelpArticle(
        slug = "log-workout",
        category = "exercise",
        title = "Log a workout",
        summary = "Record strength and cardio in one place — add exercises, log your sets, and reuse last time's numbers.",
        keywords = listOf(
            "exercise", "workout", "log", "strength", "cardio", "set", "rep", "weight",
            "run", "gym", "training",
        ),
        body = listOf(
            Block.Para(
                "The Exercise page is a day-by-day training diary that handles both strength " +
                    "(sets, reps, weight) and cardio (distance, duration) in one place. The fields " +
                    "adapt to whatever exercise you add. Your numbers and exercise names are encrypted.",
            ),
            Block.Action("Log a workout", HelpRoutes.EXERCISE),
            Block.Heading("Logging one"),
            Block.Steps(
                listOf(
                    "On the Exercise page, tap Log workout. Give it a name and pick a type.",
                    "Search the exercise library and tap a result to add it — anything not listed can be added as free text.",
                    "Log your sets: weight × reps for lifts, distance and/or duration for cardio. Add more sets, set each set's type, and mark it done.",
                    "Save. The workout appears under that day and feeds your weekly summary and volume trend.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "When you add an exercise you've done before, its sets are pre-filled from last time. Adjust them to " +
                    "match the workout you completed. Warm-up and unfinished sets are excluded from your training volume " +
                    "by default.",
            ),
            Block.Para(
                "Tracking for someone else? Use the person selector at the top to switch whose " +
                    "diary you're logging. Each workout can be edited or deleted from its card.",
            ),
        ),
    ),
    HelpArticle(
        slug = "exercise-goal",
        category = "exercise",
        title = "Weekly goal & training trends",
        summary = "Set a weekly active-minutes / workouts target and watch volume, sessions, and the trend over time.",
        keywords = listOf(
            "goal", "weekly", "active minutes", "150", "who", "volume", "trend", "progress",
            "consistency",
        ),
        body = listOf(
            Block.Para(
                "Your goal is weekly, following the WHO guideline of at least 150 active minutes a " +
                    "week. The \"This week\" card shows a ring for active minutes plus your workouts, " +
                    "working-set count, and total lifting volume.",
            ),
            Block.Action("Set your goal", HelpRoutes.EXERCISE),
            Block.Heading("What's tracked"),
            Block.Bullets(
                listOf(
                    "Active minutes & workouts this week, against your targets — tap Goal to adjust them.",
                    "Training volume (sets × reps × weight) per day, charted over 14 / 30 / 90 days.",
                    "A compact Exercise card on each person's page shows recent sessions and links back here.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Everything — volume, estimated one-rep-max, personal bests — is calculated on your " +
                    "device from your logged sets, never stored on the server. The more you log, the " +
                    "more useful the trends become.",
            ),
        ),
    ),
)

// --- Reminders & calendar ----------------------------------------------------

private val remindersCalendar = listOf(
    HelpArticle(
        slug = "calendar",
        category = "reminders-calendar",
        title = "Your calendar",
        summary = "See everyone's appointments, tests and vaccinations in one place, and act on them with a tap.",
        keywords = listOf(
            "calendar", "appointment", "appointments", "test", "vaccination",
            "schedule", "events", "agenda",
        ),
        body = listOf(
            Block.Para(
                "Your calendar is a month grid of everyone's events — appointments, tests, vaccinations and " +
                    "recurring reminders — across every person you track. Each person gets their own colour dot, so " +
                    "you can see at a glance whose day is busy. Days with more than three events show a \"+N more\" " +
                    "link that opens a list for that day.",
            ),
            Block.Heading("Add an event"),
            Block.Para(
                "Use \"Add event\" to record an appointment, lab test or vaccination. Give it a date, pick the " +
                    "person and type, and optionally add a title, notes or location. " +
                    "Your medical data is encrypted with a key unique to your family.",
            ),
            Block.Heading("Open an event"),
            Block.Para(
                "Tap any event to open its details, where you can mark it done, cancelled or missed, reschedule " +
                    "it to a future date, delete it, or jump to the person it belongs to.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "See \"Appointments: attended, missed, rescheduled\" for what each outcome does, and how " +
                    "recurring events roll forward.",
            ),
            Block.Action("Open your calendar", HelpRoutes.CALENDAR),
        ),
    ),
    HelpArticle(
        slug = "create-reminder",
        category = "reminders-calendar",
        title = "Create a recurring reminder",
        summary = "Set up a repeating nudge to log a measurement, take a supplement or record your sleep.",
        keywords = listOf(
            "reminder", "reminders", "recurring", "repeat", "every day",
            "weekly", "weekday", "nudge", "log",
        ),
        body = listOf(
            Block.Para(
                "A reminder is a repeating event that nudges you to log something regularly — a blood-pressure " +
                    "reading, a daily supplement, or last night's sleep. The Reminders tab collects all of yours in " +
                    "one agenda, with your coming appointments.",
            ),
            Block.Steps(
                listOf(
                    "Open Reminders, press Add reminder and choose for whom and what it is for: a medication, a supplement, an appointment, a measurement, sleep or something custom. A medication or supplement opens its own schedule, where you set its dose times.",
                    "Set the repeat: every N days, weeks, months or years. For weekly reminders you can also pick specific weekdays — for example Monday, Wednesday and Friday.",
                    "Choose an end condition if you want one: never, stop on a date, or stop after a set number of occurrences.",
                ),
            ),
            Block.Para(
                "Once it's running, the reminder appears on your calendar and pops up in the bell when it's due. " +
                    "Logging the thing it's about — a reading, a supplement dose — never resolves or advances the " +
                    "reminder itself: a reading clears that day's reminder, each dose clears that day's earliest one, " +
                    "and the reminder moves on to its next due day by itself, so you rarely " +
                    "have to dismiss anything by hand. A custom reminder has nothing to log, so mark it done yourself.",
            ),
            Block.Para(
                "Turn any reminder on or off with the switch beside it in the list; an appointment stays on your calendar when its reminder is off.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Supplement reminders come from a supplement's own schedule: one per dose time (for example 8am " +
                    "and 8pm), on the days it's due, at that clock time in the schedule's time zone. See " +
                    "\"Notifications and the bell\".",
            ),
            Block.Action("Go to reminders", HelpRoutes.REMINDERS),
            Block.Action("Add a supplement", HelpRoutes.SUPPLEMENTS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "notifications",
        category = "reminders-calendar",
        title = "Notifications and the bell",
        summary = "Reminders show up in the bell when they're due and tidy themselves up after you read them.",
        keywords = listOf(
            "notification", "notifications", "bell", "alert", "due",
            "supplement reminder", "mark taken", "dismiss",
        ),
        body = listOf(
            Block.Para(
                "The bell in the top bar is where due reminders and family-history nudges land. A badge shows " +
                    "how many are unread, and new ones arrive live — you don't need to refresh.",
            ),
            Block.Heading("What shows up"),
            Block.Bullets(
                listOf(
                    "Reminders — an appointment, test or recurring log that has entered its reminder window.",
                    "Family-history nudges — a gentle \"consider discussing with your doctor\" note when a close relative in a connected family logs a hereditary condition.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Notifications never store your sensitive text. The message you see is composed on your device " +
                    "from data you've already unlocked.",
            ),
            Block.Heading("They clear themselves"),
            Block.Para(
                "Once you've read a notification, it disappears on its own about 24 hours later — so the bell " +
                    "self-clears instead of piling up. Anything still unread stays put until you look at it.",
            ),
            Block.Heading("Dose reminders"),
            Block.Para(
                "Tapping a medication or supplement reminder, or a dose that is due on Today, shows whose dose it " +
                    "is and the exact regimen. Choose Taken now, Taken earlier, or a different dose to change the time " +
                    "or amount, Remind me in an hour, or Skip this dose if you are not taking it. Nothing is logged until " +
                    "you choose. A skipped dose stops its reminder and counts as not taken. Tapping the phone's own " +
                    "notification opens the same sheet, and lists every dose that is due. A reminder with a dose time " +
                    "arrives at that time in the schedule's time zone, not at the start of the day.",
            ),
            Block.Action("Open supplements", HelpRoutes.SUPPLEMENTS),
        ),
    ),
    HelpArticle(
        slug = "event-outcomes",
        category = "reminders-calendar",
        title = "Appointments: attended, missed, rescheduled",
        summary = "Record what happened to each appointment, and let recurring events roll forward either way.",
        keywords = listOf(
            "outcome", "attended", "completed", "missed", "no-show",
            "cancelled", "reschedule", "recurring",
        ),
        body = listOf(
            Block.Para(
                "Every appointment, test or vaccination starts as scheduled. When it's over, tell the app what " +
                    "happened so your history is accurate and follow-ups don't slip.",
            ),
            Block.Heading("Mark the outcome"),
            Block.Para("Open the event from your calendar and choose:"),
            Block.Bullets(
                listOf(
                    "Attended — you went; the event is marked completed.",
                    "Cancelled — it didn't go ahead.",
                    "Missed — it was a no-show.",
                ),
            ),
            Block.Para(
                "A past event that's still marked scheduled prompts you with \"what happened?\" so nothing is " +
                    "left ambiguous. Resolved events move into your Past agenda, each badged with its outcome.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Recurring events roll the series forward regardless of outcome — a missed or cancelled " +
                    "occurrence still spawns the next one, so a series never stalls just because you skipped one.",
            ),
            Block.Heading("Reschedule"),
            Block.Para(
                "Need to move an appointment? Reschedule clones it to a future date, keeping its title, notes " +
                    "and reminders, so you don't have to type it all again. " +
                    "Reschedule is unavailable for events linked to a document, a treatment course or a medication or supplement schedule.",
            ),
            Block.Para(
                "Supplement and measurement reminders are different: logging a dose or reading never resolves or " +
                    "advances them. Each one moves on to its next due day by itself. A reading clears that day's " +
                    "reminder, and each dose clears that day's earliest one. See \"Notifications and the bell\".",
            ),
            Block.Action("Open your calendar", HelpRoutes.CALENDAR),
        ),
    ),
    HelpArticle(
        slug = "screening-planner",
        category = "reminders-calendar",
        title = "The screening planner",
        summary = "See which routine screenings apply by age and sex, what's due, and schedule them.",
        keywords = listOf(
            "screening", "smear", "mammogram", "bowel", "psa", "dental", "eye test", "prevention",
        ),
        appRoute = HelpRoutes.SCREENING,
        body = listOf(
            Block.Para(
                "The Screening screen (under Records) lists the routine screenings that typically " +
                    "apply to a person by age and sex — smear tests, mammograms, bowel screening, PSA " +
                    "discussions, AAA, dental and eye checks — and whether each is due, overdue, booked, " +
                    "or up to date based on your own calendar history.",
            ),
            Block.Heading("What counts"),
            Block.Para(
                "Only an event with the type Screening and an answer to \"Which screening?\" counts. Other " +
                    "appointments never do, whatever their title. To record one you have already had, add it " +
                    "to the calendar with its date, choose the screening, then mark it as attended.",
            ),
            Block.Heading("Schedule one"),
            Block.Para(
                "Schedule creates a calendar event marked as that screening (with a 30-day reminder) that " +
                    "repeats on the screening's usual recall interval — completing it rolls the series forward like " +
                    "any recurring event.",
            ),
            Block.Heading("Family history"),
            Block.Para(
                "If a first-degree relative has a related hereditary condition on record, the planner " +
                    "adds a gentle note that guidelines often suggest starting earlier — a question to " +
                    "raise with your doctor, never a diagnosis. Matching happens on your device over " +
                    "already-decrypted records; there is no server-side list of who needs what.",
            ),
            Block.Action("Open the screening planner", HelpRoutes.SCREENING),
        ),
    ),
)

// --- Care team & admin ---------------------------------------------------------

private val careAdmin = listOf(
    HelpArticle(
        slug = "treatment-cycles",
        category = "care-admin",
        title = "Track a treatment cycle (chemo / biologics)",
        summary = "Cycle-based regimens with an at-a-glance current cycle/day and infusion-day reminders.",
        keywords = listOf(
            "treatment", "chemo", "chemotherapy", "biologic", "infusion",
            "cycle", "folfox", "regimen", "injection",
        ),
        appRoute = HelpRoutes.TREATMENTS,
        body = listOf(
            Block.Para(
                "Treatment cycles tracks cycle-based therapy — chemo, biologics, infusions. Enter " +
                    "the regimen, its start date, the cycle length, and how many cycles are planned; " +
                    "the page then shows the current cycle and day at a glance (\"C3D8\" — cycle 3, " +
                    "day 8 of a 14-day cycle), and marks the course complete when it's done.",
            ),
            Block.Para(
                "Press the bell on an active regimen to add infusion-day reminders to the calendar — " +
                    "one on day 1 of each cycle, capped at the number of cycles planned. Log " +
                    "side-effects as Episodes and injection sites as doses.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "A regimen name can reveal sensitive health information, so it is encrypted and kept out of stored " +
                    "reminder and notification text.",
            ),
            Block.Action("Go to Treatment cycles", HelpRoutes.TREATMENTS),
        ),
    ),
    HelpArticle(
        slug = "care-team",
        category = "care-admin",
        title = "Keep a care team directory",
        summary = "Doctors, clinics and pharmacies — specialties, phone numbers and notes in one place.",
        keywords = listOf(
            "doctor", "gp", "clinic", "pharmacy", "specialist", "care team", "provider", "contact",
        ),
        body = listOf(
            Block.Para(
                "The Care team page lists everyone who looks after your family. Add your GP and " +
                    "pharmacy once for the whole family, and tie a specialist to the person they treat.",
            ),
            Block.Steps(
                listOf(
                    "Open Care team and choose Add provider.",
                    "Give the provider a name, and optionally a specialty, phone, email and address.",
                    "Pick Whole family or a specific person under \"Mainly for\".",
                ),
            ),
            Block.Para(
                "Providers group by specialty, phone numbers are tap-to-call, and the directory is " +
                    "searchable from the global search.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "A provider's specialty can reveal a diagnosis, so everything about a provider — name, specialty, " +
                    "contact details — is encrypted at rest. The server decrypts these details through an audited process " +
                    "when you view them.",
            ),
            Block.Action("Open Care team", HelpRoutes.CARE_TEAM),
        ),
    ),
    // Three-way twin: shared/src/help/content/care-admin.tsx ↔ iOS Help/HelpContentB.swift (pinned by
    // web/src/pages/helpDeletionCopy.test.tsx).
    HelpArticle(
        slug = "insurance-wallet",
        category = "care-admin",
        title = "Track insurance policies & renewals",
        summary = "Policy and member numbers at hand, with a renewal countdown and a yearly reminder.",
        keywords = listOf("insurance", "policy", "member number", "renewal", "cover", "claim"),
        appRoute = HelpRoutes.INSURANCE,
        body = listOf(
            Block.Para(
                "The Insurance page stores the insurer, policy and member numbers, coverage notes, and who it covers. " +
                    "Set the renewal date to get a countdown badge — and press the bell icon on a policy to add a yearly " +
                    "renewal reminder to the calendar.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Policy and member numbers are encrypted; only the renewal date is visible to the " +
                    "server, so it can drive the countdown without learning who insures you. " +
                    "Insurance details are never fed to the AI assistant.",
            ),
            Block.Para(
                "Forwarded a bill, receipt or an explanation of benefits to your Inbox? Add it as an " +
                    "expense or a claim when you file it, and the file stays attached.",
            ),
            Block.Action("Open Insurance", HelpRoutes.INSURANCE),
        ),
    ),
    HelpArticle(
        slug = "newborn-log",
        category = "care-admin",
        title = "Log newborn care — feeds, pumping, nappies",
        summary = "One-tap logging with a running nursing timer, daily totals, and the gap since the last feed.",
        keywords = listOf(
            "newborn", "baby", "nursing", "breastfeeding", "bottle", "pump", "diaper", "nappy", "feed",
        ),
        body = listOf(
            Block.Para(
                "The Newborn page (under Reproductive health) is built for quick logging of feeds, pumping and " +
                    "nappies. Select the baby with the person switcher first.",
            ),
            Block.Bullets(
                listOf(
                    "Nurse · left / right starts a running timer — tap Finish when done and the duration is kept.",
                    "Bottle / pump asks only for the volume.",
                    "Nappy logs wet, dirty or both in one tap.",
                ),
            ),
            Block.Para(
                "The tiles above the history show the gap since the last feed and today's totals; " +
                    "each day's entries group together so you can answer \"how many feeds " +
                    "yesterday?\" at a glance.",
            ),
            Block.Action("Open the newborn log", HelpRoutes.NEWBORN),
        ),
    ),
    HelpArticle(
        slug = "data-quality",
        category = "care-admin",
        title = "Review gaps in your records",
        summary = "Check recent entries, document-processing problems and missing profile information.",
        keywords = listOf("data quality", "completeness", "stale", "missing", "console", "freshness"),
        body = listOf(
            Block.Para(
                "Data quality shows gaps in your records: the most recent entry per person per domain, documents " +
                    "stuck or failed in parsing, overdue calendar events, and people missing a sex or birth year (which " +
                    "screening and growth features rely on). It also lists dates of birth or passing that can't be right, " +
                    "and anyone recorded as their own ancestor.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "This console is built entirely from unencrypted scheduling metadata — opening it never decrypts any " +
                    "health data.",
            ),
            Block.Action("Open Data quality", HelpRoutes.DATA_QUALITY),
        ),
    ),
    HelpArticle(
        slug = "year-in-review",
        category = "care-admin",
        title = "See your year in review",
        summary = "An annual summary — workouts, episodes, appointments, adherence — composed on your device.",
        keywords = listOf("year", "review", "annual", "summary", "report", "highlights"),
        appRoute = HelpRoutes.YEAR_REVIEW,
        body = listOf(
            Block.Para(
                "Year in review summarises the last 12 months for one person: workouts and total " +
                    "training time, episodes and their trend, appointments attended, sleep nights " +
                    "logged, questionnaires taken, and current medication adherence.",
            ),
            Block.Para(
                "Everything is computed on your device from your decrypted records at the moment " +
                    "you open the page — nothing is precomputed or stored.",
            ),
            Block.Action("Open Year in review", HelpRoutes.YEAR_REVIEW),
        ),
    ),
)

// --- Sharing & connections ---------------------------------------------------

private val sharing = listOf(
    HelpArticle(
        slug = "connect-families",
        category = "sharing",
        title = "Connect with another family",
        summary = "Link two separate families through two-sided consent so you can build a shared health tree without ever sharing keys.",
        keywords = listOf("connect", "connection", "relative", "family", "request", "consent", "link units"),
        body = listOf(
            Block.Para(
                "Your family and a relative's family are separate, independently encrypted units. Connecting " +
                    "them lets you build a combined family tree and, optionally, exchange hereditary awareness — but " +
                    "the two families never share encryption keys. Nobody can read the other family's health records just " +
                    "because you are connected.",
            ),
            Block.Heading("What connecting shows"),
            Block.Para(
                "Connecting shares no health records. Neither family sees the other's people until one of them offers " +
                    "to link a person: the other family then sees that person's name and birth year before it answers. " +
                    "Either family can disconnect later, but what has already been seen can't be taken back.",
            ),
            // Connection-code lifecycle/share copy: shared/src/help/content/sharing.tsx ↔
            // iOS Help/HelpContentB.swift; frozen share sentence: connection_codes_v1.json.
            Block.Heading("How to connect"),
            Block.Para(
                "An owner or admin can create a connection code on the Connections page. It expires after 30 days. Replacing it or stopping sharing makes it stop working immediately. Existing connections and requests stay in place.",
            ),
            Block.Para(
                "Share this code with a relative. It lets them request a connection. You still choose whether to accept.",
            ),
            Block.Steps(
                listOf(
                    "Open Connections, create a code and copy it, or ask your relative for theirs.",
                    "Paste, scan or type the relative's code and send a connection request.",
                    "The other family sees the request and accepts (or rejects) it. Once accepted, the connection is live.",
                ),
            ),
            Block.Para("You may be asked to confirm it's you first, with your password or a passkey."),
            Block.Callout(
                CalloutKind.NOTE,
                "A connection links the two families, but it does not yet say who is who. The next step is to " +
                    "link relatives across families so the shared tree can appear.",
            ),
            Block.Para(
                "Either side can disconnect at any time. You choose, separately, whether their people stay in " +
                    "your tree and whether to take back the records you shared with them; records they shared with " +
                    "you stay until they take them back. Any emergency access between the two families ends in both " +
                    "directions.",
            ),
            Block.Action("Open Connections", HelpRoutes.CONNECTIONS),
        ),
    ),
    HelpArticle(
        slug = "link-relatives",
        category = "sharing",
        title = "Link relatives across families",
        summary = "Once connected, confirm which person in your tree is the same person in theirs so the combined family tree appears.",
        keywords = listOf("link", "relative", "member link", "tree", "identity", "confirm", "match"),
        body = listOf(
            Block.Para(
                "After two families are connected, you tell the app which people are the same person across both " +
                    "trees. For example, your \"Brother\" entry and your brother's own \"self\" entry in his family " +
                    "are one and the same. This is what merges the two trees into one shared view.",
            ),
            Block.Heading("What linking shows"),
            Block.Para(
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
                    "large networks show the closest linked families first.",
            ),
            Block.Heading("Linking is two-sided"),
            Block.Steps(
                listOf(
                    "On the Connections page, open the accepted connection and find the \"Linked people\" panel.",
                    "Propose a link: pick one of your people. The other family sees their name and birth year.",
                    "The other family gets a notification, picks who that is among their own people, and confirms. Once both sides agree, the link is set.",
                ),
            ),
            Block.Para(
                "If the relative you need isn't in your tree yet, you can add them inline while linking. After " +
                    "two or more families are linked, the combined family tree appears as a single connected view.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Confirmed links are also the gate for hereditary awareness: a link tells the app which people " +
                    "are blood relatives across families, which unblocks automatic family-history sharing between the " +
                    "right people.",
            ),
            Block.Action("Open Connections", HelpRoutes.CONNECTIONS),
        ),
    ),
    HelpArticle(
        slug = "share-document",
        category = "sharing",
        title = "Share a document with a doctor",
        summary = "Create a temporary, password-protected link to a document that a doctor can open without an account.",
        keywords = listOf(
            "document", "share link", "doctor", "physician", "password",
            "email", "revoke", "temporary",
        ),
        body = listOf(
            Block.Para(
                "You can create a temporary link to any single document (a scan, a lab PDF, a report) that a " +
                    "doctor can open without a DossierMD account. Your device encrypts the file before it is shared, " +
                    "every access is logged, and you can revoke the link at any time.",
            ),
            Block.Heading("Create a link"),
            Block.Steps(
                listOf(
                    "On Documents, tap the share icon on the document's row.",
                    "Choose how long the link should stay valid (1 to 90 days).",
                    "Create the link, then copy it and send it to the recipient yourself. DossierMD does not email it for you.",
                ),
            ),
            Block.Para("You may be asked to confirm it's you first, with your password or a passkey."),
            Block.Callout(
                CalloutKind.WARNING,
                "Links are password-protected by default: a one-time password is generated that the recipient " +
                    "must enter to open the link — a second layer beyond the unguessable URL. The password is shown " +
                    "only once at creation, so copy it right away and give it to the recipient by a text or a call.",
            ),
            Block.Para(
                "Each document lists its active links with view counts, and a revoke button. A revoked or " +
                    "expired link stops working immediately. To share a person's broader profile rather than one " +
                    "file, use a health report link instead.",
            ),
            Block.Action("Go to Documents", HelpRoutes.DOCUMENTS),
        ),
    ),
    HelpArticle(
        slug = "physician-report",
        category = "sharing",
        title = "Share a health report with a physician",
        summary = "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page.",
        keywords = listOf(
            "report", "physician", "doctor", "share", "share with doctor", "doctor report", "sections", "records",
            "labs", "hereditary", "password", "relative", "name", "anonymise",
            "anonymize", "pseudonymise", "third party", "privacy", "gdpr",
        ),
        body = listOf(
            Block.Para(
                "A report link shares an assembled, read-only summary of one person's profile with a doctor — " +
                    "and you decide exactly what they see. Like document links, it opens in the browser with no " +
                    "account needed, and you can revoke it anytime.",
            ),
            Block.Heading("Pick what to include"),
            Block.Para(
                "When you create the link you choose which sections appear: profile, records, measurements, " +
                    "labs, hereditary risk, supplements, and documents (document titles and dates only — to share a " +
                    "file itself, hand out a document share link). Leaving everything selected shares the full report.",
            ),
            // Copy twin of shared/src/help/content/sharing.tsx ↔ iOS Help/HelpContentB.swift.
            // The one sanctioned difference is the native renderer hold below.
            Block.Heading("Share with a doctor"),
            Block.Para(
                "Start from any of three places: Reports, Sharing & access, or a person's page. Each one " +
                    "opens the same \"Share with a doctor\" steps.",
            ),
            Block.Steps(
                listOf(
                    "Person: choose who the report is about.",
                    "Sections: tick what to include, and set how long the link stays valid.",
                    "Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.",
                    "Delivery: create a protected link, or print or save a PDF.",
                ),
            ),
            Block.Para("Copy the link and send it yourself. Give the password separately, by a text or a call."),
            Block.Callout(
                CalloutKind.NOTE,
                "Use the web app to review and share this report. You can still manage existing links here.",
            ),
            Block.Para("You may be asked to confirm it's you first, with your password or a passkey."),
            Block.Callout(
                CalloutKind.WARNING,
                "Report links are password-protected by default, and the password is shown only once. Copy it " +
                    "before you close the dialog, then give it to the recipient by a text or a call.",
            ),
            Block.Heading("The hereditary section shares your relatives' data"),
            Block.Para(
                "The hereditary risk section is different from the rest of the report: it is not about the " +
                    "patient, it is about their blood relatives — conditions you recorded for a parent, sibling, " +
                    "grandparent, and so on. When you include it, you are sharing a third party's health " +
                    "information with a clinician, on their behalf.",
            ),
            Block.Para(
                "To minimise that, DossierMD drops relatives' names from the shared report. A doctor sees the " +
                    "relationship and the condition (for example \"Brother · Type 2 diabetes, onset 2019\") but not " +
                    "who the brother is — the name carries no clinical value, since family history is meaningful by " +
                    "relationship, condition, and age of onset, not by identity.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Removing names does not anonymise family history. Relationships and conditions may still identify a " +
                    "relative to someone who knows your family. For example, \"Brother has Huntington's\" can identify the " +
                    "brother in a family with one sibling. Removing names reduces the information shared, but the " +
                    "relationships that make family history useful can still reveal identity.",
            ),
            Block.Para(
                "Consider your relatives' consent and the scope of what you share. The hereditary section is opt-in — " +
                    "it is included only if you tick it — and the review reminds you that you are sharing on your " +
                    "relatives' behalf. As with every share, the link is short-lived, password-protected, and fully " +
                    "audited, and conditions a relative marked as private (excluded from processing) never leave. Only " +
                    "include the hereditary section when it is clinically relevant and you are comfortable sharing that " +
                    "family information.",
            ),
            Block.Heading("Four kinds of access"),
            Block.Bullets(
                listOf(
                    "Reports: Choose parts of one person’s record to show a doctor, as a protected link or a printed copy.",
                    "Connections: Connect separate family accounts to share the records and family-history details you choose.",
                    "Users and logins: Give someone their own sign-in to this family’s records, with the role you choose.",
                    "Scheduled reports: Send a fresh protected report link automatically; each link remains active until it expires or you revoke it.",
                ),
            ),
            Block.Action("Go to People", HelpRoutes.PEOPLE),
        ),
    ),
    HelpArticle(
        slug = "auto-share",
        category = "sharing",
        title = "Automatic family-history sharing",
        summary = "Understand when hereditary records are shared with connected families and how family-history alerts work.",
        keywords = listOf(
            "auto-share", "hereditary", "family history", "nudge", "alert",
            "settings", "policy", "first-degree",
        ),
        body = listOf(
            Block.Para(
                "When a condition is marked as hereditary, DossierMD can share its record with connected families " +
                    "that contain close blood relatives. The default policy enables sharing of hereditary records with " +
                    "first-degree relatives, but nothing is shared until a connection is accepted and the relevant people " +
                    "are confirmed as linked. Review or change the policy in Settings before linking families.",
            ),
            Block.Heading("What it does"),
            Block.Para(
                "Automatic sharing creates a shared copy of an eligible record, so the receiving family can read its " +
                    "condition details. Private or processing-excluded records are never automatically shared. " +
                    "Separately, family-history alerts can notify first-degree relatives to consider discussing their " +
                    "history with a doctor. The alert itself is generic; condition details are available only if the " +
                    "record has also been shared.",
            ),
            Block.Heading("When alerts are sent"),
            Block.Para("A family-history alert requires all of the following:"),
            Block.Bullets(
                listOf(
                    "The two families have an accepted connection.",
                    "The relative is a confirmed link across families.",
                    "They are a first-degree blood relative — spouses and in-laws are excluded.",
                    "They have opted in to family-history alerts (on by default, toggleable in their own Settings).",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Awareness alerts are separate from sharing actual data. To send a doctor a real file or " +
                    "summary, use a document link or a physician report link.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "sharing-a-hub",
        category = "sharing",
        title = "Printing a hub for your clinician",
        summary = "Print one hub, or save it as a PDF, for an appointment.",
        keywords = listOf("print", "pdf", "hub", "clinician", "doctor", "appointment", "share"),
        body = listOf(
            Block.Para("Open a hub in the web app and choose Print. You get that hub over the window you're looking at, ready to print or save as a PDF."),
            Block.Para("A hub can't be shared as a link. To give a clinician a link, share a health report instead."),
            Block.Heading("What is left out"),
            Block.Para("Journals are never printed, and anything you've marked private is left out. The page lists what was left out on screen, not on paper. A hub linked to a condition you've marked private can't be printed, because its title could name the condition."),
            Block.Action("Open condition hubs", HelpRoutes.HUBS),
        ),
    ),
    HelpArticle(
        slug = "break-glass",
        category = "sharing",
        title = "Break-glass emergency access",
        summary = "Let a connected family request an emergency copy of your profile — with a veto window you control.",
        keywords = listOf("break glass", "emergency", "break-glass", "incapacitated", "next of kin", "veto", "emergency access"),
        body = listOf(
            Block.Para(
                "Break-glass provides delayed emergency access through your connections. You pre-authorise a " +
                    "connected family to request an emergency copy of a person's profile if you can't respond — and you " +
                    "choose the family, the sections they can receive, and a veto window before anything is released.",
            ),
            Block.Steps(
                listOf(
                    "On an accepted connection, under Emergency access, press Grant.",
                    "Pick whose profile, which sections, a veto window (how long you have to decline a request), and how " +
                        "long the released link stays valid.",
                    "Optionally turn on Include private items — otherwise records and documents you marked private stay " +
                        "out of the emergency report.",
                ),
            ),
            Block.Para(
                "When the other family requests access, you're notified and can decline during the window. If you " +
                    "don't, an emergency report link is created and shared with them, and the whole exchange — request, " +
                    "veto, release — is recorded in your activity log. You can revoke a grant, or the released link, at " +
                    "any time.",
            ),
            Block.Para(
                "Only an owner or admin of the requesting family can ask for emergency access or receive the released " +
                    "link. If that link gets lost, they can get a new one while your grant is active and you haven't " +
                    "revoked or narrowed it — the old link stops working and the expiry doesn't change. Disconnecting the " +
                    "two families ends emergency access in both directions: released links stop working.",
            ),
            Block.Para(
                "Changing a grant after a link was released: taking out a section, or turning off Include private " +
                    "items, also ends a released link that included them — you're asked first. Adding sections or " +
                    "changing the veto window leaves the link as it is. The other family's request history keeps showing " +
                    "what was actually released.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Access requires a grant you created in advance, and genetic data is never included in an emergency " +
                    "report, even with \"include private\" on.",
            ),
            Block.Action("Open Connections", HelpRoutes.CONNECTIONS),
        ),
    ),
)

// --- Privacy & security ------------------------------------------------------

private val privacySecurity = listOf(
    HelpArticle(
        slug = "how-encryption-works",
        category = "privacy-security",
        title = "How encryption works",
        summary = "Medical details are encrypted with keys unique to your family. Your devices hold the keys, and the server uses one only while your request supplies it.",
        keywords = listOf("encryption", "AES", "key", "envelope", "DEK", "privacy", "zero knowledge", "security"),
        body = listOf(
            Block.Para(
                "DossierMD is built so your sensitive health details are unreadable at rest. Your medical fields are encrypted with AES-256-GCM under keys that are unique to your family, and your devices hold those keys. The server stores no copy it can open on its own.",
            ),
            Block.Heading("The keys"),
            Block.Bullets(
                listOf(
                    "Your family's keys. One key encrypts your conditions, medications, notes, lab values and document files. A second key encrypts the items you mark Keep private.",
                    "Your password. It unlocks your copy of the family's keys on your device. It is never sent to the server.",
                    "Your recovery phrase. It unlocks a second copy of the keys, and it restores an encrypted backup.",
                    "The technical names. Your password is checked with OPAQUE, and keys are sealed with X-Wing, which is designed to hold up against quantum computers.",
                ),
            ),
            Block.Heading("What this means for you"),
            Block.Para(
                "When something needs to read your data — to show it to you, run an export, or build a report — your app sends the key with that request. The server uses it for that one task, writes an audit entry, then drops it. This is not end-to-end encryption: the server can read your data while it holds your key. A family created on an older self-hosted server may still use a key that server holds. You can review those accesses in the activity log.",
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "Your password unlocks your keys, so a forgotten password needs another way to reach them: another signed-in device, your recovery phrase, or the 72-hour recovery service where it is available. A reset started by email waits 72 hours and you can cancel it. Keep your recovery phrase safe.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "data-tiers",
        category = "privacy-security",
        title = "What is encrypted (data tiers)",
        summary = "Operational metadata stays readable; medical details are encrypted; private items are excluded from automated processing.",
        keywords = listOf(
            "tiers", "tier 0", "tier 1", "tier 2", "metadata", "encrypted",
            "exclude from processing", "private",
        ),
        body = listOf(
            Block.Para(
                "Not everything needs the same protection, so DossierMD sorts data into three tiers. This lets " +
                    "the app stay fast and useful while keeping the sensitive parts encrypted.",
            ),
            Block.Heading("The three tiers"),
            Block.Bullets(
                listOf(
                    "Tier 0 — operational metadata. Details such as a record's type, the date, and which person it belongs to. These stay readable so lists, filters and calendars work without unwrapping a key.",
                    "Tier 1 — medical content. The substance — condition and medication names, notes, lab values, people's names, document files and file names. This is always encrypted under your family's keys and only decrypted through an audited path.",
                    REGIMEN_PRIVACY_COPY + " " + "Tier 2 — private. Items you mark \"exclude from processing\". These are encrypted like Tier 1 (with a separate private key when your family's keys are held on your devices), and no background agent ever reads, indexes or includes them — they're skipped by search indexing, exports to other people, and reports.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Have a record you want kept out of any automated handling? Turn on exclude from processing on " +
                    "that record to make it Tier 2. It still shows to you; it just stays invisible to every agent.",
            ),
            Block.Para(
                "A document list can show dates and types without a key, while file names and the files themselves stay encrypted until you open them.",
            ),
        ),
    ),
    HelpArticle(
        slug = "data-regions",
        category = "privacy-security",
        title = "Where your data lives",
        summary = "Your data is stored and processed by the DossierMD server you sign in to, and that server's operator decides where it runs.",
        keywords = listOf(
            "region", "data residency", "hosting", "servers", "storage", "where", "third party", "location", "self-hosted", "operator", "GDPR",
        ),
        body = listOf(
            Block.Para(
                "Your family's data is stored and processed by the DossierMD server you sign in to. Whoever runs that " +
                    "server (you, if you host it yourself) decides where it runs, and so which country your data lives in.",
            ),
            Block.Heading("One server holds everything"),
            Block.Bullets(
                listOf(
                    "Storage. Your database records, uploaded documents and photos, and backups are kept by that server. Sensitive health details are encrypted at rest under your family key.",
                    "Keys. Each server has its own, separate encryption keys. Your family's keys never exist on another DossierMD server.",
                    "Processing. Everything that reads or works on your data — search, reports, document text extraction, reminders, AI features — runs on that server, unless its operator sets up an outside service.",
                    "Accounts. An account belongs to one server and is never replicated. Nothing is automatically copied to another server.",
                ),
            ),
            Block.Heading("Processing and external services"),
            Block.Para("Some features have specific external-service considerations:"),
            Block.Bullets(
                listOf(
                    "Document scans are OCR'd and lab values extracted by software running on the server itself.",
                    "Search indexing and the assistant run on the server. The operator's configuration determines which AI services are used. External photo estimation requires your explicit consent.",
                    "On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection.",
                    "Food databases, medical code sets (ICD-10 / SNOMED) and supplement catalogs use self-hosted copies — a barcode scan or diagnosis lookup is answered locally, never by calling an external service.",
                    "Your workout route is decrypted and drawn on your own device. The map behind it is the one exception we name: the background tiles come from OpenStreetMap, so that tile server sees which squares to draw — the rough area — never the route itself.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Connecting an integration (say Withings or Oura) pulls readings from that provider into your server, " +
                    "and a share link you create lets its recipient view exactly what you shared. Emails the server sends carry links, not your records.",
            ),
            Block.Heading("Moving to another server"),
            Block.Para(
                "Servers are independent, so there's no automatic move. You can export a portable " +
                    "archive of your data from the Your data page at any time to keep your own copy. To move an " +
                    "existing account to another server, ask the operators of both servers.",
            ),
            Block.Action("Open Your data", HelpRoutes.YOUR_DATA, outline = true),
        ),
    ),
    HelpArticle(
        slug = "audit-log",
        category = "privacy-security",
        title = "The activity log",
        summary = "Every privileged action — decryption, exports, shares — is recorded, and you can review it in Settings.",
        keywords = listOf("audit", "activity log", "history", "access", "decryption", "exports", "transparency"),
        body = listOf(
            Block.Para(
                "Because decryption is meant to be rare and intentional, DossierMD records it. The activity log " +
                    "is an append-only record of every privileged action taken on your family's data — so nothing " +
                    "happens to your records silently.",
            ),
            Block.Heading("What shows up"),
            Block.Bullets(
                listOf(
                    "Each time your family's key is used to read encrypted data.",
                    "Records, documents, measurements, labs and events being created, edited or deleted.",
                    "Exports, backups, and physician share or report links being created, viewed or revoked.",
                    "People and relationships changing, and connections or sharing with other families.",
                ),
            ),
            Block.Para(
                "Each entry shows who acted — you, another member, someone from a connected family, or a background " +
                    "worker (like the search indexer) — plus the action and when it happened. Background jobs run under " +
                    "their own identity, so automated access is just as visible as your own.",
            ),
            Block.Para(
                "When someone from a connected family acts here, such as asking for an emergency report, the entry " +
                    "starts with “Connected family” and that family's name. After the two families disconnect, it says " +
                    "“Another family”.",
            ),
            Block.Steps(
                listOf(
                    "Open Settings.",
                    "Find the Activity log card.",
                    "Scroll the newest-first list and use Load more to go back further.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Reading the log itself isn't logged (that would be endless), but it captures the actions that " +
                    "matter. The log is append-only — entries can't be edited or removed.",
            ),
            Block.Action("Open the activity log", HelpRoutes.SETTINGS),
        ),
    ),
    HelpArticle(
        slug = "recovery-and-access",
        category = "privacy-security",
        title = "Recovery phrase and account access",
        summary = "How your recovery phrase, password and sign-in fit together to protect your encrypted data.",
        keywords = listOf(
            "recovery", "password", "access", "sign in", "forgot password",
            "change password", "lockout",
        ),
        body = listOf(
            Block.Para(
                "Two separate things control access to your data: your password (how you sign in day to day) and your " +
                    "recovery phrase (a separate way to recover your family's encryption key).",
            ),
            Block.Heading("Your recovery phrase"),
            Block.Para(
                "Shown once at sign-up, the 24-word phrase is a second way to unlock your family key — independent of " +
                    "your password and of the server. It's never stored in a form we can read back. Family owners can use " +
                    "an eligible phrase for account recovery on the web if they lose access to both their password and " +
                    "email. A phrase issued to another person cannot recover the owner's login. Keep it somewhere safe " +
                    "and private — see saving your recovery phrase.",
            ),
            Block.Heading("Your password"),
            Block.Bullets(
                listOf(
                    "Use a strong, unique password (at least 12 characters).",
                    "Changing your password signs out your other sessions — existing logins stop working, so a leaked session can't linger.",
                    "Where your family's keys are held on your devices, your password also unlocks your copy of them. That is what makes the recovery phrase essential.",
                ),
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "Forgot your password? Use the email reset link while you still have access to your email. If your " +
                    "account uses a passkey and no authenticator app, the reset waits 72 hours. If you " +
                    "also lose email access and own the family, use your eligible recovery phrase on the web. If you own a family and nobody else can open its records, the reset may also need your recovery phrase, so keep it safe.",
            ),
            Block.Para(
                "After an email reset or recovery with your phrase, sign in with your new password. " +
                    "If two-factor authentication is on, you still need your authenticator or an unused two-factor recovery code.",
            ),
            Block.Heading("If you use a passkey and no authenticator app"),
            Block.Para("Signing in with your password also needs your passkey, so a stolen password isn't enough. If this device can't use passkeys, sign in on one that can, or reset your password."),
            Block.Para("A password reset waits 72 hours before it takes effect. We email you, and Settings → Security shows a notice with a Cancel reset button. To cancel, enter your current password or use a passkey you added before the reset was asked for. Your current password and passkeys keep working until then. When the reset takes effect, every device is signed out and your passkeys are removed."),
            Block.Para("Didn't ask for a reset? Use the link in the email, or Cancel reset. Recovery with your recovery phrase doesn't wait."),
            // Copy twin: shared/src/help/content/privacy-security.tsx ↔ iOS Help/HelpContentB.swift.
            Block.Heading("If you've lost your recovery phrase"),
            Block.Para("If you own a family and nobody else can open its records, a password reset normally needs your recovery phrase. Without it, you may be able to use the 72-hour recovery, if the server runs it and it is switched on for your family."),
            Block.Steps(
                listOf(
                    "Ask for a reset link, and open it on the device you will finish on. If it opens in the browser and you want to use the app, copy the link and paste it on the app's sign-in screen.",
                    "Enter your email and a new password, then choose I don't have my recovery phrase and Start the 72-hour recovery. The password that counts is the one you set when you finish.",
                    "Wait 72 hours. Keep the same browser or app: clearing its data, closing a private window or removing the app can lose the request on that device.",
                    "Open the recovery again (the sign-in page links to it) and set your new password.",
                ),
            ),
            Block.Para("We email a notice with a cancel link. Anyone who opens that link, or who signs in to the account and chooses Cancel recovery in Settings → Security, stops the request. Changing the password or the sign-in email also ends it. Until you finish, your current password and passkeys keep working. When you finish, every device is signed out and your passkeys are removed. Private items and sealed journal entries can't be recovered this way."),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    // Copy twin: shared/src/help/content/privacy-security.tsx ↔ iOS Help/HelpContentB.swift.
    HelpArticle(
        slug = "account-security",
        category = "privacy-security",
        title = "Keep your account secure",
        summary = "Add a second way to prove it's you, check your recent activity, and use the link in our security emails if something looks wrong.",
        keywords = listOf("security", "passkey", "authenticator", "two-factor", "second factor", "recent activity", "sign-in history", "this wasn't me", "new device", "stolen password", "hacked"),
        body = listOf(
            Block.Heading("Add a passkey or authenticator app"),
            Block.Para("A password can be stolen. Add a passkey or an authenticator app in Settings → Security so a stolen password isn't enough. Until you do, the app shows a Protect your health records card. Choose Set up to add one, or Not now to hide the card."),
            Block.Heading("Recent activity"),
            Block.Para("Settings → Security lists your recent sign-ins, failed sign-in attempts and changes to your password, email, passkeys and API keys. Each entry shows the time, the device or browser and the network address. Nobody else in your family can see this list."),
            Block.Para("Don't recognise something? Change your password and sign out any device you don't know."),
            Block.Heading("The \"this wasn't me\" link"),
            Block.Para("We email you when someone signs in on a new device, when your sign-in email changes, and when a password reset is waiting. Each email has a link to use if it wasn't you. The link works once, for 72 hours, and opens in your browser. Nothing changes until you press Secure my account."),
            Block.Bullets(
                listOf(
                    "New device or changed email: everyone is signed out, your API keys are revoked and your current password stops working. If your sign-in email changed after we sent the link, it goes back to the address we sent it to. A passkey or authenticator app added since that email was sent is removed; if one is, a password reset then waits 72 hours. Share links, invitations and emergency access set up from your account since then are ended. Your recovery phrase stops working, so make a new one in Settings → Security. Then we email you a link to set a new password.",
                    "Waiting password reset: the reset is cancelled. Nothing else changes.",
                ),
            ),
            Block.Heading("New devices wait an hour"),
            Block.Para("For the first hour after signing in on a new device, some changes aren't available: changing your email, setting up or turning off an authenticator app, getting new two-factor recovery codes, adding or removing a passkey, creating an API key and replacing your recovery phrase. This gives you time to act on the new-device email. You can still change your password."),
            Block.Para("A device counts as new again after it has been signed out."),
            Block.Heading("Confirming it's you before sharing"),
            Block.Para("Before you create a share link, invite someone or connect with another family, you may be asked to confirm it's you with your password or a passkey. After that you won't be asked again for a few minutes."),
            Block.Action("Open Settings", HelpRoutes.SETTINGS),
        ),
    ),
    HelpArticle(
        slug = "duress-pin",
        category = "privacy-security",
        title = "Duress PIN",
        summary = "Opens an empty app instead of refusing to unlock.",
        keywords = listOf(
            "duress", "coercion", "decoy", "app lock", "PIN", "safety", "empty", "hidden",
        ),
        body = listOf(
            Block.Para(
                "If you use a PIN app lock, you can also set a second, separate PIN — a duress PIN. " +
                    "Typing it at the unlock screen opens the app in an empty, signed-out-looking state " +
                    "instead of your real data, rather than refusing to unlock or showing an error.",
            ),
            Block.Heading("Why it opens empty rather than refusing"),
            Block.Para(
                "A wrong-PIN message, or a lock that simply won't open, tells whoever is watching that " +
                    "there's something being protected. Opening a plausible, empty app doesn't. Your real " +
                    "data is never touched by this — it stays exactly as it was, still locked behind your " +
                    "real PIN.",
            ),
            Block.Heading("Setting it up"),
            Block.Para(
                "In Settings → Security → App lock, turn on PIN app lock. The setup dialog has an " +
                    "optional \"Duress PIN\" field alongside your real one — it must be a different " +
                    "number. Leave it blank and there is no duress PIN to use.",
            ),
            Block.Heading("Widgets can give it away"),
            Block.Para(
                "Home screen widgets keep showing your last values while DossierMD is locked, and go " +
                    "blank when you enter the duress PIN. Someone watching could tell that the empty app " +
                    "is a decoy. To avoid that, remove the DossierMD widgets from your phone.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "The PIN unlock screen never mentions a duress PIN — it asks for a PIN and nothing " +
                    "else, whichever one you enter.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    // Three-way twin: shared/src/help/content/privacy-security.tsx ↔ iOS Help/HelpContentB.swift.
    HelpArticle(
        slug = "deleting-your-data",
        category = "privacy-security",
        title = "Deleting your data",
        summary = "Delete a family, leave with a choice of what stays, or close your login; understand the limits and backup window.",
        keywords = listOf("delete", "erasure", "leave", "close account", "retention", "backup", "privacy"),
        body = listOf(
            Block.Para(
                "Download an export or portable archive from Your data before deleting anything you want " +
                    "to keep.",
            ),
            Block.Heading("Delete a family"),
            Block.Para(
                "On Your data, the family's owner can choose Delete to erase the whole family. Confirm " +
                    "with DELETE, your password and your two-factor code if enabled. This cannot be undone.",
            ),
            Block.Para(
                "While a family is being deleted, access ends immediately and the status shows " +
                    "\"Deleting…\". It changes to \"Deleted\" when deletion has completed.",
            ),
            Block.Heading("Leave a family"),
            Block.Para(
                "Open Settings → Families, or your own profile menu, to leave a family shared with other " +
                    "logins. You decide what stays; you do not need an owner's permission.",
            ),
            Block.Bullets(
                listOf(
                    "Everything stays with the family — your record becomes a managed record for the family.",
                    "Only my name stays — your name, photo, relationships, relationship label, sex, birth year and deceased status remain. Your exact date of birth, blood type and date of death are cleared; other health data is deleted.",
                    "My name and hereditary conditions stay — the same basic profile and records marked hereditary remain; attached documents and other health data are deleted.",
                    "Nothing stays — remove me completely — your person record, relationships, links and health data are deleted from this family.",
                ),
            ),
            Block.Para(
                "You can also take a copy into a new personal family before removal. Save its recovery " +
                    "phrase when it is shown: you see it once.",
            ),
            Block.Para(
                "If you are the last owner, choose a new owner. If you are the only login, use Delete this family in Your data instead. Confirm with your password and two-factor code if enabled. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured. They cannot veto your choice.",
            ),
            Block.Heading("Close your account"),
            Block.Para(
                "The close-account dialog in Settings previews the families that will be erased and lets you choose what stays in each shared family, with a new owner where needed. Families only you used are erased. Your login ends immediately and is deleted after the requested deletions finish, normally within minutes. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice.",
            ),
            Block.Para(
                "Your account is closed. Deletion finishes within minutes.",
            ),
            Block.Para(
                "Operator erasures and older app versions default to Everything stays with the family in shared families; if you were the only owner, a remaining member is automatically promoted. A completion email is attempted only when email delivery is configured; deletion does not wait for the email.",
            ),
            Block.Heading("While a person is being removed"),
            Block.Para(
                "Their profile disappears from the member list immediately. During the pending window, " +
                    "family-wide lists and individual records may still show their data until the deletion " +
                    "sweep finishes.",
            ),
            Block.Heading("What deletion cannot reach"),
            Block.Para(
                "Copies you downloaded, and emails already sent, aren't affected.",
            ),
            Block.Para(
                "Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login.",
            ),
            Block.Heading("Backups"),
            Block.Para(
                "Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself.",
            ),
            Block.Action("Open Your data", HelpRoutes.YOUR_DATA, outline = true),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
)

// --- Backup & export ---------------------------------------------------------
// Twins: shared/src/help/content/backup-export.tsx ↔ iOS Help/HelpContentB.swift.

private val backupExport = listOf(
    HelpArticle(
        slug = "portable-archive",
        category = "backup-export",
        title = "Download a portable archive",
        summary = "Download a readable ZIP with your records, files and an offline viewer.",
        keywords = listOf(
            "archive", "zip", "portable", "gdpr", "longevity", "download",
            "your data", "offline viewer", "fhir",
        ),
        body = listOf(
            Block.Para(
                "The portable archive is a readable copy of your family's records and files. " +
                    "Archive contents depend on your current access. Health-history questionnaires and private journals are included only when you can access them. " +
                    "Use it to keep a long-term copy or move your data to another " +
                    "system. Find it on the Your data page (in the Data menu).",
            ),
            Block.Steps(
                listOf(
                    "Go to the Your data page (in the Data menu).",
                    "Choose Download my archive.",
                    "Save the file somewhere safe — a personal drive, a backup disk, or cloud storage you trust.",
                ),
            ),
            Block.Heading("What's inside"),
            Block.Para("The ZIP is decrypted and human-readable, and contains:"),
            Block.Bullets(
                listOf(
                    "A self-contained offline viewer (index.html) — open it by double-clicking it in a browser, without a server or internet connection. It provides read-only pages and charts for the archived data, explains any viewing limitations, and respects the features you've hidden, with a control to reveal them.",
                    "Structured JSON — one file per resource (people, relationships, records, measurements, events, documents, lab panels, supplements).",
                    "Your raw uploaded files in their original format, plus profile photos and any meal photos you took.",
                    "A FHIR bundle for moving into other health software.",
                ),
            ),
            Block.Callout(
                CalloutKind.TIP,
                "The archive is decrypted and includes records marked private or excluded from processing. Private " +
                    "journals are included only when you have access to them. Store the ZIP somewhere only authorised " +
                    "people can reach.",
            ),
            Block.Para("In a family that holds its own keys, only your device can read the words of your journal. DossierMD adds them to your archive on your device, after the download. Another person's archive never contains them. If this device cannot open some entries, the app tells you."),
            Block.Para("An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered."),
            Block.Para("The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file."),
            Block.Para("Your server's operator may enable archive upload after the required security checks. It appears only when available to your account."),
            Block.Para("Archive merge is additive and is not encrypted-backup restore."),
            Block.Action("Open Your data", HelpRoutes.YOUR_DATA),
        ),
    ),
    HelpArticle(
        slug = "export-import",
        category = "backup-export",
        title = "Export your data",
        summary = "Get a readable JSON or FHIR copy of your data.",
        keywords = listOf("export", "json", "fhir", "readable", "transfer", "your data"),
        body = listOf(
            Block.Para("Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI."),
            Block.Heading("Advanced — JSON and FHIR"),
            Block.Para("JSON includes people, relationships, medical records and document metadata, without original file bytes."),
            Block.Para("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes."),
            Block.Para("A note's DocumentReference is a mapped medical record, not an uploaded document's metadata or file. Neither feed promises all modern measurements, regimen, nutrition, workout or journal domains. FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR, and carries no conformance guarantee."),
            Block.Para("API: GET /families/{id}/export?fmt=json|fhir"),
            Block.Para("CLI: dossiermd export --family <id> --format json or dossiermd export --family <id> --format fhir."),
            Block.Para("Interactive HTTP API callers need X-Step-Up-Token from recent identity confirmation. The CLI is an operator route and does not need a browser receipt. Every readable export is audited."),
            Block.Action("Open Your data", HelpRoutes.YOUR_DATA),
        ),
    ),
    HelpArticle(
        slug = "backup-restore",
        category = "backup-export",
        title = "Encrypted backup and restore",
        summary = "Keep sensitive fields encrypted in a disaster-recovery backup, restored with its matching recovery phrase.",
        keywords = listOf(
            "backup", "restore", "encrypted", "ciphertext", "recovery phrase",
            "disaster recovery", "cli",
        ),
        body = listOf(
            Block.Para(
                "An encrypted backup restores a family's records after a server loss or rebuild. Sensitive fields " +
                    "stay encrypted during backup; operational metadata is included in readable form. Family backups do " +
                    "not include login accounts.",
            ),
            Block.Para("An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts."),
            Block.Para("You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself."),
            Block.Heading("How restore works"),
            Block.Para(
                "To restore, you supply the recovery phrase that matches the backup. The phrase unlocks a recovery " +
                    "copy of your family's encryption key and protects it under the new instance's key, so the original " +
                    "server key is never needed. Record ids are preserved during restore, which is what keeps the " +
                    "encrypted fields readable.",
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "An encrypted backup cannot be restored without its matching recovery phrase.",
            ),
            Block.Heading("Choose a backup or export format"),
            Block.Bullets(
                listOf(
                    "Encrypted backup — same-version disaster recovery; stays encrypted; needs the recovery phrase to restore.",
                    "Portable archive — best for moving across versions and keeping a readable long-term copy.",
                    "Export — a readable JSON/FHIR feed for other tools.",
                ),
            ),
            Block.Para(
                "Choose Download encrypted backup on Your data. Operators can also use the dossiermd backup and restore " +
                    "commands to manage recovery and scheduled backups.",
            ),
            Block.Para("For instructions, open Support if it is available on your instance. Do not send recovery phrases, archive passphrases or medical files in a support ticket."),
            Block.Action("Open Support", HelpRoutes.SUPPORT, outline = true),
            Block.Action("Open Your data", HelpRoutes.YOUR_DATA),
        ),
    ),
)

// --- Integrations ------------------------------------------------------------

private val integrations = listOf(
    HelpArticle(
        slug = "integrations-overview",
        category = "integrations",
        title = "Integrations: what is supported where",
        summary = "Compare common import, sync and viewing capabilities across the web, Android and iOS apps.",
        keywords = listOf(
            "integrations", "supported", "matrix", "comparison", "platforms",
            "web", "android", "ios", "import", "sync",
        ),
        body = listOf(
            Block.Para(
                "DossierMD can import health data from files and connected devices. File imports are parsed on your " +
                    "DossierMD server, food lookups use its local catalog, and the phone apps read Apple Health or Health " +
                    "Connect on your device. Availability also depends on the features enabled for your account.",
            ),
            Block.Matrix(
                listOf(
                    MatrixRow("Measurement file import (generic CSV)", Support.YES, Support.YES, Support.YES, "Upload a readings file into a person's measurements."),
                    MatrixRow("Health data import (7 platform export formats)", Support.YES, Support.YES, Support.YES, "Apple Health, Google Fit, Fitbit, Garmin, Dexcom, LibreView and generic CSV export files. Parsed on your own server; no credentials needed."),
                    MatrixRow("LibreView (FreeStyle Libre CGM)", Support.PARTIAL, Support.YES, Support.YES, "Android and iOS pull readings on-device and protect the LibreView password in the device Keystore or Keychain. Android can sync in the background; iOS syncs while the app is open. Web supports LibreView history-file imports."),
                    MatrixRow("Barcode scanning (food)", Support.PARTIAL, Support.YES, Support.YES, "Both phone apps support camera scanning; on web, scan or enter the code."),
                    MatrixRow("Open Food Facts / USDA food databases", Support.YES, Support.YES, Support.YES, "Operators import the catalog; all apps search it without external lookup requests."),
                    MatrixRow("ICD-10 / SNOMED code sets", Support.YES, Support.YES, Support.YES, "Operator-run admin import; powers coded-condition search."),
                    MatrixRow("Apple Health / Health Connect (on-device sync)", Support.NO, Support.YES, Support.YES, "The phone reads the hub on-device and sends only readings — no credentials."),
                    MatrixRow("Device / wearable batch sync (API)", Support.NO, Support.YES, Support.YES, "The phone apps push Health Connect / HealthKit readings over this endpoint."),
                    MatrixRow("DICOM imaging viewer", Support.YES, Support.PARTIAL, Support.PARTIAL, "All apps render supported slices in-app. Web also has an advanced Cornerstone viewer; native apps offer download for unsupported formats."),
                    MatrixRow("Physician share / report links", Support.YES, Support.YES, Support.YES, "Time-boxed links for documents and a person's profile report."),
                ),
            ),
            Block.Para(
                "Want to bring readings in now? See \"Import health data (CSV and devices)\". To learn how food " +
                    "search and barcodes work, read \"Food databases\".",
            ),
            Block.Action("Open integrations", HelpRoutes.INTEGRATIONS),
        ),
    ),
    HelpArticle(
        slug = "import-measurements",
        category = "integrations",
        title = "Import health data (CSV and devices)",
        summary = "Import a CSV or platform export, review the readings before saving, and keep track of their source.",
        keywords = listOf(
            "import", "csv", "measurements", "readings", "apple health", "google fit",
            "libreview", "batch", "health data source", "device",
        ),
        body = listOf(
            Block.Para(
                "You can import a file of readings into a person's measurements, including history from a glucose " +
                    "meter, a scale's app, or a platform export. The file is parsed on your DossierMD server, and " +
                    "sensitive reading values are encrypted when stored.",
            ),
            Block.Heading("Import a CSV or export file"),
            Block.Para("Open the Import data page (in the Data menu) and drop your export onto the page, or choose it from your files."),
            Block.Steps(
                listOf(
                    "Drop the file on the page — or, on a phone, tap \"Choose a health export\".",
                    "DossierMD reads it and shows you a preview before anything is saved: how many readings are new, how many you already have, how many it could not read, the dates they cover, and each metric's value range and unit — so a pounds-for-kilograms mis-read is visible before you commit to it.",
                    "Check the person the readings belong to, then press the import button. It names the exact number it is about to save.",
                    "Re-importing is safe. Readings you already have are skipped, not duplicated, so you can re-run a file after fixing a few rows in it.",
                ),
            ),
            Block.Para(
                "Seven export formats are recognised: Apple Health (export.zip), Google Fit (Takeout), " +
                    "Fitbit (Takeout), Garmin Connect (a per-metric CSV), Dexcom Clarity, LibreView glucose " +
                    "history, and a generic CSV — which needs a metric column, a value column, and a date or " +
                    "timestamp column; units and notes are optional, and blood pressure can be written as " +
                    "\"120/80\".",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "Unknown metric names become custom metrics named after the column, so nothing is dropped just " +
                    "because it does not match a built-in type.",
            ),
            Block.Heading("Where a health data source comes from"),
            Block.Para(
                "You do not register sources by hand. The first time you import a file for a person, DossierMD " +
                    "creates a health data source for that person and that format — \"Apple Health · file import\", say — " +
                    "and stamps every reading from the file with it. Import that format again and the readings join the " +
                    "same source, so its reading count and last-import date stay up to date. Sources created for you this " +
                    "way appear under Where your readings come from on the Import data page, alongside any phone or " +
                    "wearable that syncs.",
            ),
            Block.Heading("The batch endpoint and the phone apps"),
            Block.Para(
                "The Android and iOS apps can also send readings from Health Connect and Apple Health directly to " +
                    "DossierMD. File imports provide another way to add history or data your phone cannot access. See " +
                    "Apple Health and Health Connect for how that live path works.",
            ),
            Block.Action("Open Import data", HelpRoutes.IMPORT_DATA),
            Block.Action("View integrations", HelpRoutes.INTEGRATIONS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "food-databases",
        category = "integrations",
        title = "Food databases (Open Food Facts, USDA)",
        summary = "Food search and barcode lookups use the catalog on your DossierMD server.",
        keywords = listOf(
            "food", "nutrition", "open food facts", "off", "usda", "fooddata central",
            "catalog", "barcode", "search", "database",
        ),
        body = listOf(
            Block.Para(
                "When you log food, the search box looks up products in a local food catalog that lives on your " +
                    "own server. Out of the box it ships a small set of common foods, and an operator can grow it to " +
                    "millions of items by bulk-importing public databases.",
            ),
            Block.Heading("Where the data comes from"),
            Block.Para(
                "The two supported sources are Open Food Facts (community product data, including packaged goods and " +
                    "barcodes) and USDA FoodData Central (detailed nutrient data). An operator or admin downloads a dump " +
                    "and imports it once; from then on it is part of your catalog. Both sources normalise to a per-100g " +
                    "serving, and your client scales it by how much you actually ate.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "Importing is an operator task, run from the Admin panel or the command line. Everyday users " +
                    "just search a catalog that is already populated.",
            ),
            Block.Heading("Search and barcode privacy"),
            Block.Para(
                "Searching for a food and scanning a barcode both read your local database. There is no per-lookup " +
                    "call to any external service, so what you search or scan is not sent to a food-data provider. A " +
                    "scanned barcode resolves against the same local catalog the search uses.",
            ),
            Block.Para(
                "On Android and iOS the camera scans barcodes directly; on the web you can scan on supported browsers " +
                    "or type the code in. Either way the result prefills a food so you can adjust the amount and save.",
            ),
            Block.Action("Open nutrition", HelpRoutes.NUTRITION),
        ),
    ),
    HelpArticle(
        slug = "health-connect",
        category = "integrations",
        title = "Apple Health and Health Connect",
        summary = "Sync readings from your phone's health store, with permissions you control.",
        keywords = listOf(
            "apple health", "healthkit", "health connect", "google fit", "wearable",
            "steps", "vitals", "on-device", "companion", "sync",
        ),
        body = listOf(
            Block.Callout(
                CalloutKind.NOTE,
                "On-device sync is implemented in the Android and iOS apps. The web app supports file imports from " +
                    "these platforms; see Import health data (CSV and devices).",
            ),
            Block.Para(
                "Apple Health (HealthKit) and Android's Health Connect are the hubs where your phone collects steps, " +
                    "heart rate, weight, sleep and more from apps and wearables. The DossierMD phone apps read the types " +
                    "you authorise and send them to your DossierMD record. Android supports background sync; iOS syncs " +
                    "when you open the app or choose Sync now.",
            ),
            Block.Heading("The privacy model"),
            Block.Para(
                "The app reads Health Connect or HealthKit on the phone itself and pushes only the resulting readings " +
                    "to your own backend over the batch endpoint. There is no server-side cloud pull of your health " +
                    "platform: the server never holds Apple or Google credentials and never reaches out to those accounts " +
                    "on its own.",
            ),
            Block.Para(
                "Readings travel to DossierMD over an encrypted connection. The server then encrypts sensitive values " +
                    "under your family's key before storing them. Your phone's health-store permissions control which " +
                    "types DossierMD can read.",
            ),
            Block.Heading("Bringing older history in"),
            Block.Para(
                "The first phone sync requests up to a year of available history, subject to the platform's " +
                    "permissions and the data in your health store. For older history, most platforms can export a file. " +
                    "Apple Health produces an export.zip, Google Fit exports through Takeout, and many devices export " +
                    "CSVs. Drop any of those on the Import data page and the readings flow straight into the right " +
                    "person.",
            ),
            Block.Action("View integrations", HelpRoutes.INTEGRATIONS),
            Block.Action("Import a file instead", HelpRoutes.IMPORT_DATA, outline = true),
        ),
    ),
)

// --- Settings & account ------------------------------------------------------

private val settingsAccount = listOf(
    HelpArticle(
        slug = "units-and-coding",
        category = "settings-account",
        title = "Units and medical coding",
        summary = "Set your theme, the medical code system used for conditions, and the units used for food.",
        keywords = listOf(
            "theme", "dark mode", "light mode", "ICD-10", "SNOMED", "taxonomy",
            "metric", "imperial", "grams", "ounces", "appearance",
        ),
        body = listOf(
            Block.Para(
                "A few preferences in Settings shape how DossierMD looks and how it stores the things you record.",
            ),
            Block.Heading("Appearance"),
            Block.Para(
                "Under Appearance you can switch between Light, Dark, and System themes. System follows whatever " +
                    "your device is set to, so the app flips automatically at sunset if you have that enabled.",
            ),
            Block.Heading("Medical coding (taxonomy)"),
            Block.Para(
                "When you pick a condition or allergy from the suggestion list, DossierMD can attach a standard code " +
                    "so your records line up with a recognised vocabulary. Choose ICD-10, SNOMED CT, or none. Free text " +
                    "remains available with any setting; adding a code is optional.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "This only applies to new records you save going forward. Existing records keep the code they " +
                    "were saved with; switching does not re-map them.",
            ),
            Block.Heading("Food units"),
            Block.Para(
                "The Food and nutrition units setting (Metric grams and millilitres, or Imperial ounces and " +
                    "fluid ounces) controls only how serving sizes are shown and entered in Nutrition. It is separate " +
                    "from your body units (height and weight), which stay on your device. Calories are always kcal and " +
                    "macros are always grams.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS),
        ),
    ),
    HelpArticle(
        slug = "members-and-seats",
        category = "settings-account",
        title = "Members, logins and invites",
        summary = "Invite people to sign in to your family, understand managed people versus logins, and read your limits.",
        keywords = listOf(
            "invite", "login", "user", "member", "managed", "seat",
            "quota", "storage", "role", "owner", "admin",
        ),
        body = listOf(
            Block.Para(
                "There are two kinds of people in a family. A managed person is someone you track but who has no " +
                    "login — a child, a parent, a relative whose history you record. A login member is someone with " +
                    "their own account who can sign in and see the family.",
            ),
            Block.Heading("Invite someone to sign in"),
            Block.Steps(
                listOf(
                    "Open Users and choose Invite user (only owners and admins can do this).",
                    "Enter their email and pick a role. They get an emailed link to accept; the link is also shown so you can copy it yourself.",
                    "If they are already a managed person in your tree, the invite can let them claim that exact person on accept — so all the history you already recorded for them stays attached.",
                ),
            ),
            Block.Para("You may be asked to confirm it's you first, with your password or a passkey."),
            Block.Para("They'll need a code sent to the invited email address before they can accept."),
            Block.Para("Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting."),
            Block.Callout(CalloutKind.NOTE, "One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family."),
            Block.Para("A handover invitation creates their account and moves their record after they confirm the code sent to the invited email address and finish setting up their account."),
            Block.Para("Owner and Admin invitations start with view-only access. An owner must confirm the invited role in Users before the person can make changes. If asked to verify their email address, they need to do that first. Declining the role leaves view-only access. Can edit and View only invitations take effect when accepted."),
            Block.Heading("Seats and storage"),
            Block.Para("Each family has limits on tracked people, login users and total storage. Plan & limits shows your current usage and allowances, including any operator-set limits. Backup and export remain available on every plan and when billing is off."),
            Block.Para("Plan & limits shows whether billing is available for your account. Where it is not, your server's operator sets the limits."),
            Block.Para(
                "Removing a login does not delete their records — that person simply becomes managed again and " +
                    "can be re-invited later.",
            ),
            Block.Action("Plan & limits", HelpRoutes.PLAN),
            Block.Action("Manage users", HelpRoutes.USERS),
            Block.Action("Add a person", HelpRoutes.PEOPLE, outline = true),
        ),
    ),
    HelpArticle(
        slug = "profile-photos",
        category = "settings-account",
        title = "Profile photos and avatars",
        summary = "Upload an encrypted profile photo, or use the generated initials avatar.",
        keywords = listOf("photo", "avatar", "picture", "initials", "encrypted", "profile", "image"),
        body = listOf(
            Block.Para(
                "Every person can have a profile photo. It is treated like the rest of your health data: the " +
                    "image itself is encrypted at rest under your family key, and only a tiny flag (that a photo " +
                    "exists) is stored in the clear so the app can show an avatar without unlocking anything.",
            ),
            Block.Heading("Add or change a photo"),
            Block.Steps(
                listOf(
                    "Open People and tap the person to open their page.",
                    "Use the avatar at the top of their profile to upload an image.",
                    "The new photo appears immediately, everywhere that person is shown — the people list, both tree views, their page, and the account menu.",
                ),
            ),
            Block.Heading("The generated avatar"),
            Block.Para(
                "Until you upload a photo, DossierMD shows the person's initials on a soft gradient. The colour is " +
                    "derived from their name, so the same person looks identical on every screen and even across the web " +
                    "and Android apps.",
            ),
            Block.Callout(
                CalloutKind.TIP,
                "A profile photo is optional. If you prefer not to upload one, the initials avatar remains available.",
            ),
            Block.Action("Open People", HelpRoutes.PEOPLE),
        ),
    ),
    // Three-way twin: shared/src/help/content/settings-account.tsx ↔ iOS Help/HelpContentB.swift.
    HelpArticle(
        slug = "change-email",
        category = "settings-account",
        title = "Verify or change your email",
        summary = "Check your email verification status and confirm a new sign-in address.",
        keywords = listOf("email", "verify", "verified", "unverified", "change email", "sign in", "code"),
        body = listOf(
            Block.Para("Open Settings → Security to verify or change your sign-in email."),
            Block.Heading("Verify your email"),
            Block.Para(
                "Verified means you have confirmed your email address. Unverified means you still need to " +
                    "confirm it.",
            ),
            Block.Para("If your email shows Unverified, tap Verify and enter the code we send."),
            Block.Para("Accounts created through an invitation are verified when you confirm the invitation code."),
            Block.Heading("Changing your email"),
            Block.Para("Choose Change email and enter the new address and your current password."),
            Block.Para(
                "We email a code to the new address if the address can be used. Your sign-in email changes " +
                    "only once you enter it (or open the link). After that you sign in again with the new address, " +
                    "and we let the old address know.",
            ),
            Block.Para("To stop a change you haven't confirmed yet, choose Cancel change. The code and link then stop working."),
            Block.Para("We also send the old address a link that undoes the change for 72 hours."),
            Block.Para("If you signed in on a new device, you can change your email one hour after that."),
            Block.Action("Open Settings", HelpRoutes.SETTINGS),
        ),
    ),
    HelpArticle(
        slug = "close-account",
        category = "settings-account",
        title = "Close your account",
        summary = "Review the families that will be erased and choose what stays in each shared family before your login is deleted.",
        keywords = listOf(
            "close", "delete account", "erasure", "shared",
            "retention", "preview", "leave", "sign out forever",
        ),
        body = listOf(
            Block.Para(
                "You can close your account from the bottom of Settings. Closing ends your login immediately. " +
                    "When closure completes, your login and credentials are deleted.",
            ),
            Block.Callout(
                CalloutKind.WARNING,
                "Closing an account cannot be undone. Download an export or portable archive from Your data " +
                    "before closing if you want to keep a copy.",
            ),
            Block.Heading("Review before closing"),
            Block.Para(
                "Before you confirm, the dialog shows a preview of the families that will be erased and the families shared with other logins. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice.",
            ),
            Block.Para(
                "Families where you are the only login are erased. For each family shared with other logins, " +
                    "choose what stays:",
            ),
            Block.Bullets(
                listOf(
                    "Everything stays with the family — your record becomes a managed record for the family.",
                    "Only my name stays — your name, photo, relationships, relationship label, sex, birth year and deceased status remain. Your exact date of birth, blood type and date of death are cleared; other health data is deleted.",
                    "My name and hereditary conditions stay — the same basic profile and records marked hereditary remain; attached documents and other health data are deleted.",
                    "Nothing stays — remove me completely — your person record, relationships, links and health data are deleted from this family.",
                ),
            ),
            Block.Para(
                "If you are the last owner of a shared family, use its new-owner picker to choose a remaining member to take over. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured.",
            ),
            Block.Para(
                "Confirm the closure. Your password and two-factor code, if enabled, are required for every account closure.",
            ),
            Block.Heading("After closing"),
            Block.Para(
                "Your account is closed. Deletion finishes within minutes.",
            ),
            Block.Para(
                "Your login is deleted after the requested family and person deletions finish. A completion email " +
                    "is attempted only when email delivery is configured; deletion does not wait for the email.",
            ),
            Block.Para(
                "Operator erasures and older app versions default to Everything stays with the family in shared families. If you were the only owner, an active remaining member is automatically promoted: an admin first, then a member, then a viewer, longest-standing within each role.",
            ),
            Block.Heading("What closure cannot reach"),
            Block.Para(
                "Copies you downloaded, and emails already sent, aren't affected.",
            ),
            Block.Para(
                "Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login.",
            ),
            Block.Para(
                "Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "If you want to keep your login, leave a shared family and choose whether to take a copy into a " +
                    "new personal family instead of closing your account.",
            ),
            Block.Action("Open Settings", HelpRoutes.SETTINGS, outline = true),
        ),
    ),
    HelpArticle(
        slug = "admin-panel",
        category = "settings-account",
        title = "Operator console",
        summary = "The operator console is a separate app for site administration, with its own login.",
        keywords = listOf(
            "admin", "operator", "console", "feature flags", "site admin",
            "audit", "import", "food", "ICD-10", "SNOMED",
        ),
        body = listOf(
            Block.Para(
                "Site administration is for the person who runs this instance — the operator. The operator console is " +
                    "a separate app with its own URL, accounts and sessions. A patient login does not provide access to " +
                    "the console.",
            ),
            Block.Heading("What the console can do"),
            Block.Bullets(
                listOf(
                    "Instance stats — totals across the server: accounts, operators, tracked people, documents, storage, and audit events.",
                    "Patient user directory — activate or deactivate any login (which ends its sessions immediately).",
                    "Feature flags — switch features on/off across web and Android for everyone, a subset of users/families, or by country.",
                    "Operator accounts — manage who can sign in to the console and at what role.",
                    "Global audit log — every privileged action across all families plus system and operator events.",
                    "Bulk imports — load full food databases (Open Food Facts, USDA) and the complete ICD-10 and SNOMED CT code sets, searched locally with no external lookups at request time.",
                ),
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "To create the first operator, the operator runs the dossiermd create-admin CLI command, " +
                    "then signs in to the console.",
            ),
        ),
    ),
    HelpArticle(
        slug = "using-the-api",
        category = "settings-account",
        title = "Using the DossierMD API",
        summary = "Connect your own scripts or other software with API keys — what keys can do, how to create one safely, and how to revoke it.",
        keywords = listOf(
            "api", "api key", "developer", "token", "script",
            "integration", "curl", "programmatic", "revoke",
        ),
        body = listOf(
            Block.Para(
                "The developer API lets software you choose — a backup script, a spreadsheet exporter, " +
                    "a smart-scale bridge — read or add data in your family, using an API key instead of " +
                    "your password.",
            ),
            Block.Callout(
                CalloutKind.NOTE,
                "API keys are optional. You need one only when connecting your own scripts or third-party tools.",
            ),
            Block.Heading("Creating a key"),
            Block.Para("Creating a key asks for your current password and, if two-factor authentication is on, a code from your app or a recovery code."),
            Block.Para("If you signed in on a new device, you can create a key one hour after that."),
            Block.Para(
                "Open Settings → Advanced → API keys to create, view or revoke a key.",
            ),
            Block.Steps(
                listOf(
                    "Open Settings → Advanced → API keys and choose Create API key.",
                    "Name it after what will use it (for example \"Weight-tracking script\") and pick its access. Read only is the recommended default — it can look at data but never change it. Only grant Read & write (or specific permissions under Custom) if the tool needs to add entries.",
                    "Copy the key when it is shown. It appears exactly once — after you close the dialog it can never be viewed again (only replaced with a new key).",
                ),
            ),
            Block.Para(
                "Keys expire after 90 days by default (changeable under Advanced options) — a safety net " +
                    "for keys you forget about. An expired or revoked key simply stops working; the data it " +
                    "accessed is untouched.",
            ),
            Block.Heading("Using it"),
            Block.Para("Send the key as a bearer token to the /api/v1 endpoints."),
            // Copy twin: shared settings-account.tsx ↔ iOS HelpContentB.swift.
            Block.Para("The API reference is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/."),
            Block.Heading("Staying safe"),
            Block.Para(
                "Treat a key like a password: it grants exactly the access you chose, to your family's data, " +
                "until it expires or you revoke it. Revoke a key in Settings → Advanced → Developer on the web, " +
                "or Settings → Advanced → API keys on Android or iOS, and it stops working immediately. You can " +
                "also check each key's recent request count there. Password change, password reset, account " +
                "recovery, email change and account closure revoke every API key automatically. \"Sign out " +
                "everywhere\" keeps API keys active; revoke them in those settings.",
            ),
            // (2026-11-12): the same sweep ends AI-assistant connections. Copy twin: shared
            // settings-account.tsx ↔ iOS HelpContentB.swift.
            Block.Para("The same events disconnect every AI assistant as well. \"Sign out everywhere\" leaves AI assistants connected too."),
            Block.Para("A password reset that has to wait revokes keys only when it takes effect."),
            Block.Action("Open API keys", HelpRoutes.API_KEYS),
        ),
    ),
    // Copy twin (2026-11-12): shared settings-account.tsx ↔ iOS HelpContentB.swift. Each block is
    // one literal, pinned verbatim by tests/test_account_help_copy.py. The web's inline link to the
    // page is the closing action here. No appRoute: like web (no FLAG_BY_ROUTE entry), the article stays
    // visible with the feature off — it says "If you don't see it there, it is switched off".
    HelpArticle(
        slug = "ai-assistants",
        category = "settings-account",
        title = "AI assistants",
        summary = "Connect Claude or ChatGPT to your family's records: what it can see, how adding entries works, and how to disconnect.",
        keywords = listOf("ai", "assistant", "claude", "chatgpt", "mcp", "connector", "chatbot", "token"),
        body = listOf(
            Block.Para("An AI assistant such as Claude or ChatGPT can read your family's health records and answer questions about them. If you allow it, it can also add readings, doses and calendar entries. Connect one from Settings → Advanced → AI assistants. If you don't see it there, it is switched off on your server."),
            Block.Heading("Connect Claude or ChatGPT"),
            Block.Steps(
                listOf(
                    "Copy the connection address from the AI assistants page.",
                    "In Claude or ChatGPT, add a custom connector and paste the address.",
                    "DossierMD opens and asks you to sign in if you aren't already. Pick the family and choose Read only or Read and add entries. Read only is chosen for you.",
                    "Select Allow, and you're sent back to the assistant.",
                ),
            ),
            Block.Heading("Connect Claude on your computer"),
            Block.Para("Claude on your computer connects with a token instead of signing in. On the AI assistants page, select Create a token, give it a name, and choose its access and when it expires. The token is shown once, with a ready-made command and a ready-made settings block to copy. The settings block runs the small DossierMD bridge script (dossiermd_mcp_bridge.py): save the script on your computer and put its location in the settings block. Treat a token like a password."),
            Block.Heading("What an assistant can see"),
            Block.Para("An assistant can read the people in the family you connected and their measurements, lab results, conditions and other records, medications, calendar, sleep and exercise, and the names of their documents (not what's inside them). Private items are never shared. Cycle tracking, the journal, genetics and insurance are not available to assistants in this version."),
            Block.Heading("Adding entries"),
            Block.Para("With Read and add entries, an assistant can add one reading, one dose or one calendar entry at a time. It shows you exactly what it wants to add first, and adds nothing until you confirm. It can't change or delete anything. Readings it adds are labelled Assistant, with the assistant's name. Doses and calendar entries it adds carry no such label, so they look like ones you added yourself. If you can only view a family's records, an assistant you connect can only read."),
            Block.Heading("Where your data goes"),
            Block.Para("Before you allow an assistant, DossierMD shows where your data will be sent, for example claude.ai. That is the address of the service the assistant runs on: everything the assistant reads goes there. On the AI assistants page, a connection may say \"Data goes to\" followed by that address. Once your data is there, that service's own terms apply to it, and DossierMD can't take it back."),
            Block.Heading("Disconnecting"),
            Block.Para("Select Disconnect next to a connection on the AI assistants page and it stops working at once. If you sign in to the same assistant more than once, each sign-in is its own connection with its own access: disconnect the ones you no longer use. A token also stops when it expires. Changing or resetting your password, account recovery, changing your email address and closing your account disconnect every assistant automatically. \"Sign out everywhere\" doesn't: disconnect them on the AI assistants page."),
            Block.Action("Open AI assistants", HelpRoutes.AI_ASSISTANTS),
        ),
    ),
)

/** All help articles, aggregated in the same category order as web content/index.ts. */
val HELP_ARTICLES: List<HelpArticle> =
    gettingStarted + peopleTree + recordsDocuments + measurementsLabs + supplements +
        nutritionSleep + exercise + remindersCalendar + careAdmin + sharing + privacySecurity +
        backupExport + integrations + settingsAccount

private val ARTICLE_BY_SLUG = HELP_ARTICLES.associateBy { it.slug }
private val CATEGORY_BY_SLUG = HELP_CATEGORIES.associateBy { it.slug }

fun helpArticle(slug: String?): HelpArticle? = slug?.let { ARTICLE_BY_SLUG[it] }

fun helpCategory(slug: String): HelpCategory? = CATEGORY_BY_SLUG[slug]

fun articlesInCategory(catSlug: String): List<HelpArticle> =
    HELP_ARTICLES.filter { it.category == catSlug }

/**
 * Is the app feature an article is ABOUT actually available to this reader? An article with no
 * [HelpArticle.appRoute] is general guidance and always shows; one about a feature this
 * deployment doesn't ship (six ship switched off) is hidden everywhere the registry is read —
 * category lists and their counts, search hits, prev/next siblings, and opening it by slug — so
 * the help center can't advertise a page whose route bounces the reader home.
 *
 * The route -> flag mapping is the CALLER's business (ui/AppRoot.kt derives it from `navGroups`,
 * so there is no second mapping to drift). Twin: shared/src/help/context.tsx `useArticleVisible`,
 * iOS Help/HelpContentB.swift `helpArticleVisible`.
 */
fun helpArticleVisible(article: HelpArticle, isRouteEnabled: (String) -> Boolean): Boolean =
    article.appRoute?.let(isRouteEnabled) ?: true

// Twins: shared/src/help/registry.ts and iOS Help/HelpContentB.swift.
const val HELP_NO_MATCHES = "No articles match all those words. Try fewer words or browse a topic."
const val HELP_NOT_FOUND = "Article not found"
const val HELP_UNAVAILABLE = "This help article is unavailable."
const val HELP_SEARCH = "Search help"
const val HELP_BROWSE = "Browse help"

// ECMAScript whitespace, matching shared/src/help/registry.ts's \s (including NBSP/BOM).
private val HELP_SPACE = Regex("[\\u0009-\\u000d\\u0020\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]+")
internal fun foldHelp(text: String): String = text.lowercase().replace(HELP_SPACE, " ").trim(' ')

/** AND eligibility then phrase/alias/weights/title/slug, using UTF-16 ordinal order.
 * Twins: shared/src/help/registry.ts, iOS Help/HelpContentB.swift. */
internal fun rankHelpArticles(
    query: String, articles: List<HelpArticle>, categories: List<HelpCategory>, limit: Int = 20,
): List<HelpArticle> {
    val terms = foldHelp(query).split(" ").filter { it.isNotEmpty() }.distinct()
    if (terms.isEmpty() || limit <= 0) return emptyList()
    val phrase = terms.joinToString(" ")
    data class Hit(val article: HelpArticle, val title: String, val phrase: Boolean, val alias: Boolean, val score: Int)
    return articles.mapNotNull { article ->
        val title = foldHelp(article.title)
        val summary = foldHelp(article.summary)
        val aliases = article.keywords.map(::foldHelp)
        val keywords = aliases.joinToString(" ")
        val category = foldHelp(categories.find { it.slug == article.category }?.title.orEmpty())
        if (!terms.all { term -> listOf(title, summary, keywords, category).any { it.contains(term) } }) return@mapNotNull null
        var score = 0
        for (term in terms) {
            if (title.contains(term)) score += if (title.startsWith(term)) 12 else 8
            if (summary.contains(term)) score += 4
            if (keywords.contains(term)) score += 3
            if (category.contains(term)) score += 1
        }
        Hit(article, title, title.contains(phrase), terms.size > 1 && phrase in aliases, score)
    }.sortedWith(compareByDescending<Hit> { it.phrase }.thenByDescending { it.alias }
        .thenByDescending { it.score }.thenBy { it.title }.thenBy { it.article.slug })
        .take(limit).map { it.article }
}

fun searchHelp(query: String, limit: Int = 20): List<HelpArticle> =
    rankHelpArticles(query, HELP_ARTICLES, HELP_CATEGORIES, limit)
