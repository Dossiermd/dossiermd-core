import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "understand-record",
    category: "records-documents",
    title: "Understand a record and its evidence",
    summary: "Choose source passages, review evidence, and understand the limits of saved explanations.",
    keywords: ["explanation", "understand", "evidence", "context", "basic", "offline"],
    related: ["record-conditions", "upload-documents"],
    Body: () => (<>
      <p>When your operator makes this feature available, choose Understand this record from a medical record, document, lab panel, medication, or supplement. All medical-record types are supported, including older medication and lab-result entries. Check the person, title, and recorded date before reading.</p>
      <p>Start with Using this record. Choose specific parts reveals the source fields or passages; keep at least one primary passage selected. Add related records offers dated records for the same person with the reason they are suggested. Nothing is included automatically. You can change the selection and request a new result while the previous saved result remains labelled separately.</p>
      <p>A generated explanation starts with What this record says, followed by Terms explained, the plan recorded in the document or record, What remains unclear, and Questions to take to an appointment. Related-source connections are separate. The recorded plan describes what was documented at that time; it is not a new instruction. Definitions are reference material, not evidence that a diagnosis is true. This feature does not diagnose, recommend treatment, interpret scans, or invent instructions.</p>
      <p>Numbered View source buttons show exact selected text with its source title and date. Show original opens the original only when you ask; closing it returns to your reading. Selected fields are not the full source. For documents, coverage limits stay visible and About this explanation holds extraction details. If a file preview cannot be read, use the extracted text or download the original. Android opens ordinary document files in the system viewer; web and iOS use their existing previews.</p>
      <p>Compare with an earlier record lets you explicitly choose one other record for the same person. The comparison shows literal changes, unchanged details and anything that cannot be compared, with evidence from each selected side. A higher or lower number does not mean improvement or worsening. Missing values mean Not recorded in this selection. Unknown dates, different tests or units and incomplete selections can prevent a comparison; no model is needed.</p>
      <p>Suggested appointment questions belong to a generated explanation, not to the source record. Authorized editors can save up to three existing suggestions with that explanation or remove them. Saved appointment questions includes accessible older explanations and lets you return to their evidence. Saved with this explanation means the selection is shared with people who already have access, not a private note or a calendar event.</p>
      <p>A source marked private cannot be processed. Changing a source or access can make a saved result unavailable. Read-only family members can read authorized saved explanations, comparisons and questions but cannot create, delete or change them.</p>
      <p>If generation is unavailable, Original text and details shows selected source fields and available product definitions without generating a summary. A failed generation is shown as a failure. The feature is disabled by default while model and human review gates remain pending. The public demo can show synthetic basic saved reads and literal comparisons only when an operator explicitly targets it; demo reads never generate and demo writes stay denied.</p>
      <p>Native apps can retain encrypted saved explanations, comparisons and selected questions offline. Offline access cannot confirm later source or permission changes, and original document files are not saved in this vault. Saving or removing questions requires a live authorized connection. Account or family changes clear the explanation cache. The web clears its explanation query and mutation data at those boundaries, including while the reader is closed.</p>
      <p>Encrypted backups retain explanation data. Portable archives include eligible saved explanations, literal comparisons, selected appointment questions and their citations in the offline viewer, with current-check or historical labels. Imported explanations remain historical copies; they are not newly generated or verified clinical advice. The offline viewer cannot generate, change saved questions, contact a model, or open external reference links.</p>
    </>),
  },
  {
    slug: "record-conditions",
    category: "records-documents",
    title: "Record a condition, medication, or allergy",
    summary: "Add diagnoses, prescriptions, allergies and more to any person, with dates and details.",
    keywords: [
      "condition",
      "diagnosis",
      "medication",
      "prescription",
      "allergy",
      "intolerance",
      "record",
      "dose",
      "reaction",
    ],
    appRoute: "/people",
    related: ["coded-conditions", "upload-documents"],
    Body: () => (
      <>
        <p>
          Health records live on each <strong>person</strong>. Open someone from{" "}
          <HelpLink to="/people">People &amp; tree</HelpLink>, then add a record from their page. Pick
          the type that fits — condition or diagnosis, medication, allergy, intolerance, procedure,
          visit, immunization, or a plain note.
        </p>
        <Steps>
          {[
            <p>Open the person and choose <strong>Add record</strong>.</p>,
            <p>
              Select a <strong>type</strong> and give it a title (e.g. "Asthma" or "Amoxicillin").
            </p>,
            <p>
              Set the <strong>date</strong> it started or occurred. Add an end date if it has resolved
              or a course has finished; leave it blank for something ongoing.
            </p>,
            <p>Fill in any type-specific details, then save.</p>,
          ]}
        </Steps>
        <h2>Type-specific details</h2>
        <ul>
          <li>
            <strong>Medications</strong> capture dose, unit, frequency, route, prescriber, and whether
            to take with food.
          </li>
          <li>
            <strong>Allergies and intolerances</strong> capture the reaction and its severity.
          </li>
        </ul>
        <Callout kind="tip">
          <p>
            Not sure of the exact day? Enter your best guess and tick{" "}
            <strong>Approximate date</strong> — the date then shows with a leading <code>~</code>{" "}
            everywhere it appears.
          </p>
        </Callout>
        <p>
          The title and details are encrypted; only the type and dates are stored in plain form so
          your timelines can be ordered. Mark a record <strong>private</strong> to keep it out of
          automated processing and sharing. Your own readable exports and portable archives can
          still include it.
        </p>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">
            Add a person
          </HelpAction>
          <HelpLink to="/people">Go to People &amp; tree</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "coded-conditions",
    category: "records-documents",
    title: "Coded conditions (ICD-10 / SNOMED)",
    summary: "Match a condition or allergy to a standard medical code — while free text always works.",
    keywords: [
      "icd-10",
      "icd10",
      "snomed",
      "code",
      "coding",
      "taxonomy",
      "autocomplete",
      "standard",
      "vocabulary",
    ],
    appRoute: "/people",
    related: ["record-conditions"],
    Body: () => (
      <>
        <p>
          When you add a <strong>condition</strong> or <strong>allergy</strong>, the title field is an
          autocomplete. As you type, it suggests standard medical terms and tags each one with the
          code it would apply under your family's preferred taxonomy — <strong>ICD-10</strong> or{" "}
          <strong>SNOMED CT</strong>.
        </p>
        <h2>How coding gets applied</h2>
        <ul>
          <li>
            Pick a suggestion whose name <strong>exactly matches</strong> your entry and the record is
            saved with that standard code attached.
          </li>
          <li>
            The dialog confirms this live — it shows "Coded as ICD-10/SNOMED &lt;code&gt;" when a match
            is applied, or "saved as free text" otherwise.
          </li>
          <li>
            <strong>Free text always works.</strong> If nothing fits, just type your own wording and
            save — coding is optional, never required.
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Codes make your records conform to a recognised vocabulary for future processing and
            sharing, but the code and its description are kept just as private as the title — they're
            encrypted alongside it.
          </p>
        </Callout>
        <p>
          Choose which standard to use (ICD-10, SNOMED, or none) in{" "}
          <HelpLink to="/help/units-and-coding">units and coding settings</HelpLink>. An operator can
          load the full ICD-10 and SNOMED code sets so the autocomplete searches far beyond the common
          terms.
        </p>
      </>
    ),
  },
  {
    slug: "upload-documents",
    category: "records-documents",
    title: "Upload documents and scans",
    summary: "Store PDFs, images and reports encrypted at rest, filter them, and link them to conditions.",
    keywords: [
      "upload",
      "document",
      "pdf",
      "image",
      "report",
      "scan",
      "zip",
      "password",
      "filter",
      "link",
    ],
    appRoute: "/documents",
    related: ["record-conditions", "view-dicom", "document-collections"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/documents">Documents</HelpLink> area holds your files — lab PDFs, letters,
          discharge summaries, photos of paperwork, and more. Every file is{" "}
          <strong>encrypted at rest</strong> under your family's key; only basic metadata (filename,
          type, date, size) stays in plain form so lists and filters work without unlocking anything.
        </p>
        <ActionRow>
          <HelpAction to="/documents" intent="upload-document">
            Upload a document
          </HelpAction>
        </ActionRow>
        <h2>Uploading</h2>
        <Steps>
          {[
            <p>Choose a file, pick the person it belongs to, and set a type and date.</p>,
            <p>Save — it appears in the list immediately and can be previewed or downloaded in-app.</p>,
          ]}
        </Steps>
        <p>
          {
            "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle. If a file doesn't pass, it's removed and you'll get a notification."
          }
        </p>
        <h2>Supported file types</h2>
        <p>You can upload almost anything; these preview in-app, and everything else downloads:</p>
        <ul className="ml-5 list-disc space-y-1">
          <li>
            <strong>PDF</strong> — previewed inline; text-layer and scanned (OCR'd) PDFs can have
            readings extracted.
          </li>
          <li>
            <strong>Images</strong> — JPEG, PNG, GIF, WebP, BMP, SVG, TIFF (OCR'd for readings).
          </li>
          <li>
            <strong>Medical imaging</strong> — DICOM (<code>.dcm</code>), single slices or whole
            studies (see <HelpLink to="/help/view-dicom">viewing DICOM</HelpLink>).
          </li>
          <li>
            <strong>Documents</strong> — Word (<code>.docx</code>), RTF, and plain text/CSV/Markdown.
          </li>
          <li>
            <strong>Email</strong> — <code>.eml</code> messages (e.g. results forwarded by a clinic).
          </li>
          <li>
            <strong>Zip archives</strong> — unpacked into one document each; <strong>password
            protected</strong> PDF/Office/zip are handled (you're asked for the password once).
          </li>
          <li>
            Niche formats (e.g. <code>.ket</code>, <code>.cdax</code>) are stored as-is and can be
            downloaded.
          </li>
        </ul>
        <Callout kind="tip">
          <p>
            Opened the <HelpLink to="/documents">review</HelpLink> for a document and saw no readings?
            That's normal for letters/labs with no vitals — use <strong>View document</strong> there
            to read the original, then add any readings manually.
          </p>
        </Callout>
        <h2>Find what you need</h2>
        <p>
          Filter the list by <strong>person</strong>, <strong>type</strong>, or <strong>year</strong>,
          and link a document to a condition so the two stay connected — the file then shows up on that
          record, and the record on the file.
        </p>
        <Callout kind="tip">
          <p>
            Upload a <strong>.zip</strong> and it unpacks into one document per file. A{" "}
            <strong>password-protected PDF or Office file</strong> is detected on upload — you're
            prompted for the password once, the file is decrypted and stored, and you never need the
            password again.
          </p>
        </Callout>
        <p>
          For imaging studies with many slices, see{" "}
          <HelpLink to="/help/view-dicom">viewing DICOM</HelpLink> and{" "}
          <HelpLink to="/help/document-collections">scan studies and collections</HelpLink>.
        </p>
      </>
    ),
  },
  {
    slug: "view-dicom",
    category: "records-documents",
    title: "View medical imaging (DICOM)",
    summary: "Browse DICOM scans in the app with a series viewer and an advanced Cornerstone viewer.",
    keywords: [
      "dicom",
      "imaging",
      "scan",
      "x-ray",
      "ct",
      "mri",
      "series",
      "cornerstone",
      "viewer",
      "window level",
    ],
    appRoute: "/documents",
    related: ["upload-documents", "document-collections"],
    Body: () => (
      <>
        <p>
          DossierMD can show <strong>DICOM</strong> medical images right in the browser — no separate
          software — with files decrypted on the fly through the secure boundary, never sent anywhere.
          There are two viewers.
        </p>
        <h2>Series viewer (default)</h2>
        <p>
          The lightweight default is a <strong>scrollable image stack</strong>: drag the slider, use
          the arrow keys, or scroll the wheel to move through slices, with automatic
          window/level. It renders uncompressed images and browser-native JPEG instantly.
        </p>
        <h2>Advanced viewer (Cornerstone)</h2>
        <p>
          Open the advanced viewer (the microscope button) for the full toolkit, powered by
          Cornerstone3D:
        </p>
        <ul>
          <li>
            <strong>Compressed transfer syntaxes</strong> — JPEG 2000, JPEG-LS and others.
          </li>
          <li>Left-drag window/level, right-drag zoom, middle-drag pan, wheel to scroll the stack.</li>
        </ul>
        <Callout kind="note">
          <p>
            Some compressed or multi-frame slices the lightweight viewer can't draw will offer{" "}
            <strong>download</strong> instead — open the advanced viewer, or download and use a desktop
            DICOM tool.
          </p>
        </Callout>
        <p>
          Got a whole folder of slices from one scan? Group them as a{" "}
          <HelpLink to="/help/document-collections">collection</HelpLink> and browse the full series.
        </p>
      </>
    ),
  },
  {
    slug: "document-collections",
    category: "records-documents",
    title: "Scan studies and collections",
    summary: "Upload a whole folder or zip of DICOM slices as one collection and browse the series together.",
    keywords: [
      "collection",
      "folder",
      "study",
      "series",
      "dicom",
      "slices",
      "zip",
      "scan study",
      "group",
    ],
    appRoute: "/documents",
    related: ["view-dicom", "upload-documents"],
    Body: () => (
      <>
        <p>
          A scan study is often dozens or hundreds of DICOM slices that belong together. A{" "}
          <strong>collection</strong> keeps them grouped as one item instead of flooding your document
          list with loose files.
        </p>
        <h2>Create a collection</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/documents">Documents</HelpLink> page, choose to upload a
              collection.
            </p>,
            <p>
              Pick a <strong>folder</strong> (the picker sends every file inside) or a single{" "}
              <strong>.zip</strong> — the zip is unpacked into the same collection.
            </p>,
            <p>Name it, choose the person, and upload. Every file is encrypted at rest like any other.</p>,
          ]}
        </Steps>
        <h2>Browsing</h2>
        <p>
          Collections appear as <strong>cards</strong> in Documents (with a file count and total size),
          separate from loose files. Open a card to step through its slices in order, and use the{" "}
          <HelpLink to="/help/view-dicom">DICOM viewers</HelpLink> — the scrollable series stack or the
          advanced Cornerstone viewer — to read the study.
        </p>
        <Callout kind="tip">
          <p>
            Removing a collection <strong>never destroys the files</strong> — you can delete the slices
            too, or just ungroup them back into loose documents.
          </p>
        </Callout>
        <p>
          To let a clinician see a file, see{" "}
          <HelpLink to="/help/share-document">sharing a document</HelpLink>.
        </p>
      </>
    ),
  },
  // Three-way twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContent.swift (pinned by
  // web/src/pages/helpDeletionCopy.test.tsx).
  {
    slug: "email-in",
    category: "records-documents",
    title: "Forward emails into DossierMD",
    summary:
      "Send results, letters and appointment emails to your own address, then file them from your Inbox.",
    keywords: [
      "email",
      "forward",
      "forwarding",
      "inbox",
      "email in",
      "appointment",
      "results",
      "letter",
      "ics",
      "gmail",
      "outlook",
      "auto-forward",
      "private",
    ],
    appRoute: "/inbox",
    related: ["upload-documents", "document-collections"],
    Body: () => (
      <>
        <p>
          Email in gives your login its own private address. Anything you forward to it waits in
          your <HelpLink to="/inbox">Inbox</HelpLink> until you file it — nothing is added to anyone's
          record until you say so.
        </p>
        <h2>Turn it on</h2>
        {/* TWIN: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContent.swift (email-in). */}
        <p>Turn on Email-in to get your forwarding address, then add the address you will forward from.</p>
        <Steps>
          {[
            <p key="1">
              Open <HelpLink to="/settings#email-in">Settings → Email in</HelpLink>, or the empty Inbox.
            </p>,
            <p key="2">Review the current email-processing policy, including where emails are processed and how long the provider keeps them.</p>,
            <p key="3">Choose Agree and turn on Email-in, or Not now to leave setup without changing anything.</p>,
            <p key="4">Copy your new forwarding address and update any forwarding rules to use it.</p>,
            <p key="5">Under Trusted senders, add and confirm the addresses you will forward from. Your verified sign-in email needs no additional link.</p>,
          ]}
        </Steps>
        <p>Check your sender address for a confirmation email and open its link. Until confirmed, emails from this sender wait for your approval.</p>
        <p>Emails from this confirmed address can be processed automatically when sender checks pass.</p>
        <p>You chose to accept this sender. Emails can be processed automatically when sender checks pass.</p>
        <p>If Settings shows this warning, follow it: This server doesn't check attachments for viruses. Only open files you were expecting.</p>
        <h2>Forward something</h2>
        <p>
          Forward the email as you normally would. From a confirmed or accepted sender it can be processed automatically when sender checks pass:
          we keep the email and its real attachments, drop logos and tracking images, suggest who
          it's about, and look for appointments (including calendar invites). Anything from an
          address you haven't trusted waits, unopened, under From an unknown sender until you
          accept it.
        </p>
        <Callout kind="tip">
          <p>
            Most mail apps can forward automatically with a rule — for example, every message from
            your lab's portal. Look for Rules, Filters or Forwarding in your mail settings. Some
            providers first send a confirmation code to the forwarding address: it arrives in your
            Inbox under From an unknown sender, with the code in its subject.
          </p>
        </Callout>
        <p>
          Files that can run code — such as programs, scripts, shortcuts, disk images, macro-enabled Office
          files and web pages — are blocked and never kept.
        </p>
        <h2>File it</h2>
        <p>
          Open the email in your Inbox, check the person, choose which attachments to keep and what
          to do with any appointment, then choose File. The email and each attachment you keep are
          saved as separate documents, each with the type you chose, and any lab values go to
          the usual review.
          Items you don't file are deleted after 30 days; the original always stays in your
          mailbox. You can also add an appointment, a new medication or a medication change from
          the same screen — it's saved when you file.
        </p>
        <Callout kind="note">
          <p>
            Add #private to the subject to keep an email private — we won't read it, and whatever you
            file from it is never analysed or auto-shared.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "genetics",
    category: "records-documents",
    title: "Record genetic test results",
    summary: "Record gene variants, classifications and zygosity, with processing excluded by default.",
    keywords: ["genetics", "gene", "variant", "dna", "brca", "pathogenic", "zygosity", "carrier", "genetic"],
    appRoute: "/genetics",
    related: ["record-conditions", "how-encryption-works"],
    Body: () => (
      <>
        <p>
          The <HelpLink to="/genetics">Genetics</HelpLink> page records variant-level results
          from a clinical panel or a consumer test — gene, variant notation, zygosity, the lab's
          classification (e.g. "pathogenic"), and the associated condition. It's person-scoped:
          pick the person first.
        </p>
        <Callout kind="note">
          <p>
            Genetic results can reveal sensitive information about you and your blood relatives.
            They are encrypted on the server and <strong>excluded from processing by default</strong>.
            Structured genetic variants are not included in the assistant, family-history sharing
            or shared physician reports. They are included in encrypted backups and your own
            portable archive; the portable archive is decrypted, so store it securely.
          </p>
        </Callout>
        <p>
          A classification reflects a lab's interpretation at the time of testing and can change
          over time — discuss any result with a clinician or genetic counsellor.
        </p>
      </>
    ),
  },
];
