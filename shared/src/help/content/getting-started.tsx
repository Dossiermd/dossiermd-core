import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "welcome",
    category: "getting-started",
    title: "What is DossierMD?",
    summary: "Organise your medical records and family health history, with sensitive details encrypted at rest.",
    keywords: ["overview", "intro", "about", "what is", "privacy"],
    appRoute: "/",
    related: ["create-account", "save-your-recovery-phrase", "the-basics"],
    Body: () => (
      <>
        <p>
          DossierMD helps you <strong>organise your own and your family's health information</strong>.
          You can record conditions, medications and allergies; upload documents and
          scans; track vitals, lab results, supplements, nutrition and sleep; build a family health
          tree; and choose which information to share with a doctor. Sensitive health details are
          encrypted at rest and decrypted through an audited process when needed.
        </p>
        <h2>Privacy, family history and your data</h2>
        <ul>
          <li>
            <strong>Encryption.</strong> Your medical details are encrypted with a key unique
            to your family. See <HelpLink to="/help/how-encryption-works">how encryption works</HelpLink>.
          </li>
          <li>
            <strong>Family history.</strong> Track relatives and hereditary conditions, and connect
            with other families' trees without sharing keys.
          </li>
          <li>
            <strong>Backup and export.</strong> Download a readable copy of your data, or use an
            encrypted backup for recovery.
          </li>
        </ul>
        <ActionRow>
          <HelpAction to="/register">Create your account</HelpAction>
          <HelpLink to="/">Go to your dashboard</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "create-account",
    category: "getting-started",
    title: "Create your account",
    summary: "Sign up on the web, verify your email, and save your recovery phrase.",
    keywords: ["sign up", "register", "new account", "family name", "terms", "consent", "18 or older"],
    appRoute: "/register",
    related: ["welcome", "save-your-recovery-phrase"],
    Body: () => (
      <>
        <p>Create your account and save the recovery phrase before adding your health information.</p>
        <Steps>
          <p>
            Open the <HelpLink to="/register">sign-up page</HelpLink> in the web app and enter your email, a strong
            password (at least 12 characters), your name, and the country where you live.
          </p>
          <p>
            Give your <strong>family</strong> a name. A "family" is your private space — even if it's
            just you. You can invite others later if your plan allows it.
          </p>
          <p>
            Tick the three confirmations: <em>"I confirm that I am 18 or older."</em>,{" "}
            <em>"I agree to the Terms of Service and acknowledge the Privacy Policy."</em> (the form
            links to both when the server provides them), and <em>"I explicitly consent to the operator of this server storing and processing my health
            data to provide the record-keeping features I choose to use."</em>{" "}
            <strong>Create account</strong> stays disabled until all three are ticked.
          </p>
          <p>
            After you sign up we email you a 6-digit code (and a link). Enter the code,
            or open the link and enter your password, to finish creating your account. Your recovery phrase is shown after
            that step.
          </p>
          <p>
            <strong>Save your recovery phrase.</strong> Write
            it down — it's your last-resort key for restoring your data from a backup or if you ever
            lose access to both your password and your email. (A forgotten password alone is
            recovered by email reset.)
          </p>
        </Steps>
        <Callout kind="warning">
          <p>
            This recovery phrase is shown <strong>once</strong>. Save it before continuing —
            see <HelpLink to="/help/save-your-recovery-phrase">saving your recovery phrase</HelpLink>.
          </p>
        </Callout>
        <p>
          Creating an account from an invitation, or from a link to set up your own account when
          someone hands your record over to you, asks for the same three confirmations.
        </p>
        <ActionRow>
          <HelpAction to="/register">Create your account</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "save-your-recovery-phrase",
    category: "getting-started",
    title: "Save your recovery phrase",
    summary: "The 24-word phrase shown at sign-up is the key to recovering your data.",
    keywords: ["recovery", "mnemonic", "24 words", "lost password", "forgot password", "backup key"],
    related: ["create-account", "how-encryption-works"],
    Body: () => (
      <>
        <p>
          When you register, DossierMD shows a <strong>24-word recovery phrase</strong>. Because your
          data is encrypted, this phrase is your last-resort key: it restores your data from a backup
          or onto a new server. Family owners can also use an eligible phrase for account recovery
          on the web if they lose access to both their password and email. A forgotten password
          alone is recovered by email reset, without a phrase.
        </p>
        <ul>
          <li>Write it down on paper, or store it in a password manager.</li>
          <li>Keep it somewhere only you can reach — anyone with it could restore your data.</li>
          <li>It's shown once and never stored in a form we can read back.</li>
        </ul>
        <p>
          If you lose the phrase while you still have access, an owner or admin can issue a replacement
          in <strong>Settings → Security</strong> after entering their current password. Save the new
          phrase securely. Replacing it invalidates the old phrase for future recovery; older backups
          still need the phrase they were created with.
        </p>
        <Callout kind="note">
          <p>
            A forgotten password can be reset by email. If you also lose email access, the family
            owner's recovery phrase can provide a last-resort account recovery path on the web.
            An encrypted backup requires its matching recovery phrase to restore.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "the-basics",
    category: "getting-started",
    title: "Find your way around",
    summary: "Use the dashboard and navigation, and add your first person.",
    keywords: ["navigation", "dashboard", "sidebar", "home", "first steps"],
    appRoute: "/",
    related: ["welcome", "add-a-person"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/">dashboard</HelpLink> shows upcoming reminders, calendar events, recent
          activity and a family overview. Use the navigation to open areas such as People &amp; tree,
          Documents and Supplements. The navigation layout varies by device.
        </p>
        <h2>Start by adding a person</h2>
        <p>
          Most things in DossierMD attach to a <strong>person</strong> — you, a child, or a relative.
          Add yourself first, then anyone whose health you want to track.
        </p>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">Add your first person</HelpAction>
          <HelpLink to="/people">Go to People &amp; tree</HelpLink>
        </ActionRow>
      </>
    ),
  },
  // Twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContent.swift — identical voice article copy.
  {
    slug: "voice-logging",
    category: "getting-started",
    title: "Log by voice",
    summary: "Say what to log — a dose, a reading, your mood, a meal or a workout — then check it and confirm.",
    keywords: ["voice", "speak", "microphone", "mic", "dictate", "hands-free", "say"],
    related: ["the-basics", "log-doses", "food-diary"],
    Body: () => (
      <>
        <p>{"Use the microphone and say what happened. DossierMD turns it into a card for you to check. Nothing is saved until you tap Confirm & log. In the browser, the button is called Confirm & save."}</p>
        <p>{"On Android and iOS, press and hold + to start talking straight away."}</p>
        <h2>{"What you can say"}</h2>
        <ul>
          <li>{"Medications and supplements — \"I took my vitamin D\"."}</li>
          <li>{"Readings — \"weight is 82 kilos\", \"blood pressure 120 over 80\", \"glucose 5.6\" — and your own custom series by name, like \"energy 7\"."}</li>
          <li>{"Water, sleep and doses — \"drank two glasses of water\", \"slept from 11pm to 6:30am\", \"8 units of NovoRapid\"."}</li>
          <li>{"Mood and journal — \"mood 4\", \"I feel anxious\"."}</li>
          <li>{"Symptoms — \"migraine 7 out of 10\", \"I have a headache\"."}</li>
          <li>{"Food — \"had two eggs on toast for breakfast\"."}</li>
          <li>{"Exercise — \"ran 5 km in 28 minutes\", \"30 minutes of yoga\"."}</li>
        </ul>
        <h2>{"When, who, and several at once"}</h2>
        <ul>
          <li>{"Say when: \"yesterday\", \"this morning\" or \"at 7:30 pm\" — up to 30 days back."}</li>
          <li>{"Say who: \"Emma's temperature is 38.5\" logs it for Emma."}</li>
          <li>{"Say several things at once — \"took my vitamin D and magnesium\" — and each becomes its own row. Untick any you don't want."}</li>
        </ul>
        <h2>{"Check it before it's saved"}</h2>
        <p>{"Each row shows what will be saved, for whom and when. If a word was misheard, fix it under What I heard (Heard on phones) and choose Re-read, or change the type, the measurement, the person, the time or any value. A reading that looks unusual asks you to confirm it first (Save anyway in the browser), and after saving you can choose Undo. A mood or note added to your journal isn't undone this way — edit it on the Journal page."}</p>
        <Callout kind="note">
          <p>{"On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection. Offline, log from the page itself. In the browser, recording stops when you pause. You can always type instead."}</p>
        </Callout>
      </>
    ),
  },
  {
    slug: "voice-capture",
    category: "getting-started",
    title: "Voice capture",
    summary: "What it can log and how to correct it.",
    keywords: ["voice", "microphone", "mic", "speak", "dictation", "speech", "log by voice", "review", "misheard", "transcript"],
    related: ["the-basics", "log-doses", "food-diary"],
    Body: () => (
      <>
        <p>{"Tap the microphone to log something by speaking instead of typing — \"I took my vitamin D\", \"weight is 82 kilos\", \"slept 7 hours\". A type-instead field is always there too, for when speech isn't available or you'd rather not talk out loud."}</p>
        <p>{"On Android and iOS, press and hold + to start talking straight away."}</p>
        <h2>{"What it can log"}</h2>
        <ul>
          <li>{"A supplement or medication dose"}</li>
          <li>{"A measurement, such as weight, blood pressure or a glucose reading"}</li>
          <li>{"Water"}</li>
          <li>{"Sleep"}</li>
          <li>{"A one-off dose you're not tracking as a regular supplement"}</li>
          <li>{"Mood and journal"}</li>
          <li>{"Symptoms"}</li>
          <li>{"Food"}</li>
          <li>{"Exercise"}</li>
        </ul>
        <h2>{"Nothing saves until you confirm"}</h2>
        <p>{"After you speak, a review card shows what was heard and who it's for. Check the fields, edit anything that's wrong, then confirm to save it to that person's record — or dismiss the card and nothing is written."}</p>
        <h2>{"If it misheard you"}</h2>
        <p>{"Edit the fields directly on the review card, or tap Start over and try again — by voice, or by typing it instead."}</p>
        <Callout kind="note">
          <p>{"On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection."}</p>
        </Callout>
      </>
    ),
  },
  {
    slug: "not-medical-advice",
    category: "getting-started",
    title: "DossierMD doesn't give medical advice",
    summary:
      "What DossierMD is (a record-keeping tool) and what it isn't (a medical device or a source of medical advice).",
    keywords: [
      "medical advice",
      "diagnosis",
      "disclaimer",
      "not a medical device",
      "informational",
      "screening",
      "reference range",
      "emergency",
      "regulation",
    ],
    appRoute: "/",
    related: ["welcome", "how-encryption-works"],
    Body: () => (
      <>
        <p>
          DossierMD is a <strong>personal health record-keeping tool</strong>. It helps you store,
          organise, and share your own and your family's health information. It is{" "}
          <strong>not a medical device</strong>, and it does{" "}
          <strong>not provide medical advice, diagnosis, or treatment</strong>.
        </p>
        <h2>What the numbers and labels mean</h2>
        <p>
          Throughout the app you'll see reference ranges, "normal" bands, blood-pressure and BMI
          categories, lab-result flags, screening-questionnaire scores, and hereditary-risk
          indicators. These are <strong>informational only</strong> — general guidance computed
          from your data and public reference values. They can be wrong for your situation, your
          lab may use different ranges, and they are <strong>not a diagnosis</strong>.
        </p>
        <Callout kind="warning">
          <p>
            Always consult a qualified healthcare professional for any medical decision, and never
            disregard or delay professional advice because of something you saw here. In an
            emergency, contact your local emergency number.
          </p>
        </Callout>
        <h2>Screening questionnaires</h2>
        <p>
          Tools like PHQ-9 or GAD-7 are <strong>screening aids</strong>, not diagnostic tests. A
          score is a starting point for a conversation with a professional — nothing more.
        </p>
        <p>
          You'll be asked to acknowledge this once when you first sign in, and you'll see short
          reminders next to interpretive figures across the app.
        </p>
      </>
    ),
  },
];
