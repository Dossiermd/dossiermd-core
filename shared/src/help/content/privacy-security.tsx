import { REGIMEN_PRIVACY_COPY } from "../../regimenPrivacy";
import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "how-encryption-works",
    category: "privacy-security",
    title: "How encryption works",
    summary: "Medical details are encrypted with keys unique to your family. Your devices hold the keys, and the server uses one only while your request supplies it.",
    keywords: ["encryption", "AES", "key", "envelope", "DEK", "privacy", "zero knowledge", "security"],
    related: ["data-tiers", "data-regions", "recovery-and-access", "audit-log"],
    Body: () => (
      <>
        <p>
          DossierMD is built so your sensitive health details are unreadable at rest. Your medical fields are encrypted with AES-256-GCM under keys that are unique to your family, and your devices hold those keys. The server stores no copy it can open on its own.
        </p>
        <h2>The keys</h2>
        <ul>
          <li>
            <strong>Your family's keys.</strong> One key encrypts your conditions, medications, notes, lab values and document files. A second key encrypts the items you mark Keep private.
          </li>
          <li>
            <strong>Your password.</strong> It unlocks your copy of the family's keys on your device. It is never sent to the server.
          </li>
          <li>
            <strong>Your recovery phrase.</strong> It unlocks a second copy of the keys, and it restores an encrypted backup.
          </li>
          <li>
            <strong>The technical names.</strong> Your password is checked with OPAQUE, and keys are sealed with X-Wing, which is designed to hold up against quantum computers.
          </li>
        </ul>
        <h2>What this means for you</h2>
        <p>
          When something needs to read your data — to show it to you, run an export, or build a report — your app sends the key with that request. The server uses it <strong>for that one task, writes an audit entry, then drops it</strong>. This is not end-to-end encryption: the server can read your data while it holds your key. A family created on an older self-hosted server may still use a key that server holds. You can review those accesses in{" "}
          <HelpLink to="/help/audit-log">the activity log</HelpLink>.
        </p>
        <Callout kind="warning">
          <p>
            Your password unlocks your keys, so a forgotten password needs another way to reach them: another signed-in device, <HelpLink to="/help/save-your-recovery-phrase">your recovery phrase</HelpLink>, or the 72-hour recovery service where it is available. A reset started by email waits 72 hours and you can cancel it. Keep your recovery phrase safe.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/settings" variant="outline">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "data-tiers",
    category: "privacy-security",
    title: "What is encrypted (data tiers)",
    summary: "Operational metadata stays readable; medical details are encrypted; private items are excluded from automated processing.",
    keywords: ["tiers", "tier 0", "tier 1", "tier 2", "metadata", "encrypted", "exclude from processing", "private"],
    related: ["how-encryption-works", "audit-log"],
    Body: () => (
      <>
        <p>
          Not everything needs the same protection, so DossierMD sorts data into three tiers. This
          lets the app stay fast and useful while keeping the sensitive parts encrypted.
        </p>
        <h2>The three tiers</h2>
        <ul>
          <li>
            <strong>Tier 0 — operational metadata.</strong> Details such as a
            record's type, the date, and which person it belongs to. These stay readable so lists,
            filters and calendars work <em>without</em> unwrapping a key.
          </li>
          <li>
            <strong>Tier 1 — medical content.</strong> The substance — condition and medication
            names, notes, lab values, people's names, document files and file names. This is always encrypted under your
            family's keys and only decrypted through an audited path.
          </li>
          <li>
            <span>{REGIMEN_PRIVACY_COPY}</span>{" "}<strong>Tier 2 — private.</strong> Items you mark <strong>"exclude from
            processing"</strong>. These are encrypted like Tier 1 (with a separate private key when your family's keys are held on your devices), and no background agent ever
            reads, indexes or includes them — they're skipped by search indexing, exports to other
            people, and reports.
          </li>
        </ul>
        <Callout kind="tip">
          <p>
            Have a record you want kept out of any automated handling? Turn on <strong>exclude from
            processing</strong> on that record to make it Tier 2. It still shows to you; it just stays
            invisible to every agent.
          </p>
        </Callout>
        <p>
          A document list can show dates and types without a key, while file names and the files themselves stay encrypted until you open them — see <HelpLink to="/help/how-encryption-works">how encryption works</HelpLink>.
        </p>
      </>
    ),
  },
  {
    slug: "data-regions",
    category: "privacy-security",
    title: "Where your data lives",
    summary: "Your data is stored and processed by the DossierMD server you sign in to, and that server's operator decides where it runs.",
    keywords: ["region", "data residency", "hosting", "servers", "storage", "where", "third party", "location", "self-hosted", "operator", "GDPR"],
    related: ["how-encryption-works", "data-tiers", "portable-archive"],
    Body: () => (
      <>
        <p>
          Your family's data is stored and processed by the DossierMD server you sign in to. Whoever runs that server (you, if you host it yourself) decides where it runs, and so which country your data lives in.
        </p>
        <h2>One server holds everything</h2>
        <ul>
          <li><strong>Storage.</strong> Your database records, uploaded documents and photos, and backups are kept by that server. Sensitive health details are encrypted at rest under your family key.</li>
          <li><strong>Keys.</strong> Each server has its own, separate encryption keys. Your family's keys never exist on another DossierMD server.</li>
          <li><strong>Processing.</strong> Everything that reads or works on your data — search, reports, document text extraction, reminders, AI features — runs on that server, unless its operator sets up an outside service.</li>
          <li><strong>Accounts.</strong> An account belongs to one server and is never replicated. Nothing is automatically copied to another server.</li>
        </ul>
        <h2>Processing and external services</h2>
        <p>Some features have specific external-service considerations:</p>
        <ul>
          <li>Document scans are OCR'd and lab values extracted by software running on the server itself.</li>
          <li>Search indexing and the assistant run on the server. The operator's configuration determines which AI services are used. External photo estimation requires your explicit consent.</li>
          <li>On Android and iOS, speech is recognised on the device only; if private recognition is unavailable, type instead. Web can recognise speech on-device after an optional model download, or transcribe on your DossierMD server. Only the recognised text goes to DossierMD for parsing. Voice logging needs a connection.</li>
          <li>Food databases, medical code sets (ICD-10 / SNOMED) and supplement catalogs use self-hosted copies — a barcode scan or diagnosis lookup is answered locally, never by calling an external service.</li>
          <li>
            Your workout route is decrypted and drawn on your own device. The map{" "}
            <em>behind</em> it is the one exception we name: the background tiles come from
            OpenStreetMap, so that tile server sees which squares to draw — the rough area — never
            the route itself.
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Connecting an integration
            (say Withings or Oura) pulls readings <em>from</em> that provider <em>into</em> your
            server, and a share link you create lets its recipient view exactly what you shared.
            Emails the server sends carry links, not your records.
          </p>
        </Callout>
        <h2>Moving to another server</h2>
        <p>
          Servers are independent, so there's no automatic move. You can{" "}
          <HelpLink to="/help/portable-archive">export a portable archive</HelpLink> of your data from
          the <strong>Your data</strong> page at any time to keep your own copy. To move an existing
          account to another server, ask the operators of both servers.
        </p>
        <ActionRow>
          <HelpAction to="/your-data" variant="outline">Open Your data</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "audit-log",
    category: "privacy-security",
    title: "The activity log",
    summary: "Every privileged action — decryption, exports, shares — is recorded, and you can review it in Settings.",
    keywords: ["audit", "activity log", "history", "access", "decryption", "exports", "transparency"],
    appRoute: "/settings",
    related: ["how-encryption-works", "data-tiers"],
    Body: () => (
      <>
        <p>
          Because decryption is meant to be rare and intentional, DossierMD records it. The
          <strong> activity log</strong> is an append-only record of every privileged action taken on
          your family's data — so nothing happens to your records silently.
        </p>
        <h2>What shows up</h2>
        <ul>
          <li>Each time your family's key is used to read encrypted data.</li>
          <li>Records, documents, measurements, labs and events being created, edited or deleted.</li>
          <li>Exports, backups, and physician share or report links being created, viewed or revoked.</li>
          <li>People and relationships changing, and connections or sharing with other families.</li>
        </ul>
        <p>
          Each entry shows <strong>who</strong> acted — you, another member, someone from a connected
          family, or a background worker (like the search indexer) — plus the action and when it
          happened. Background jobs run under their own identity, so automated access is just as visible
          as your own.
        </p>
        <p>
          When someone from a connected family acts here, such as asking for an emergency report, the
          entry starts with “Connected family” and that family's name. After the two families
          disconnect, it says “Another family”.
        </p>
        <Steps>
          {[
            <p>Open <HelpLink to="/settings">Settings</HelpLink>.</p>,
            <p>Find the <strong>Activity log</strong> card.</p>,
            <p>Scroll the newest-first list and use <strong>Load more</strong> to go back further.</p>,
          ]}
        </Steps>
        <Callout kind="note">
          <p>
            Reading the log itself isn't logged (that would be endless), but it captures the actions
            that matter. The log is append-only — entries can't be edited or removed.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/settings">Open the activity log</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "recovery-and-access",
    category: "privacy-security",
    title: "Recovery phrase and account access",
    summary: "How your recovery phrase, password and sign-in fit together to protect your encrypted data.",
    keywords: ["recovery", "password", "access", "sign in", "forgot password", "change password", "lockout"],
    related: ["save-your-recovery-phrase", "how-encryption-works", "audit-log"],
    Body: () => (
      <>
        <p>
          Two separate things control access to your data: your <strong>password</strong> (how you
          sign in day to day) and your <strong>recovery phrase</strong> (a separate way to recover
          your family's encryption key).
        </p>
        <h2>Your recovery phrase</h2>
        <p>
          Shown <strong>once</strong> at sign-up, the 24-word phrase is a second way to unlock your
          family key — independent of your password and of the server. It's never stored in a form
          we can read back. Family owners can use an eligible phrase for account recovery on the web
          if they lose access to both their password and email. A phrase issued to another person
          cannot recover the owner's login. Keep it somewhere safe and private — see <HelpLink to="/help/save-your-recovery-phrase">saving your
          recovery phrase</HelpLink>.
        </p>
        <h2>Your password</h2>
        <ul>
          <li>Use a strong, unique password (at least 12 characters).</li>
          <li>
            Changing your password <strong>signs out your other sessions</strong> — existing logins
            stop working, so a leaked session can't linger.
          </li>
          <li>
            Where your family's keys are held on your devices, your password also unlocks your copy of them. That is what makes the recovery phrase essential.
          </li>
        </ul>
        <Callout kind="warning">
          <p>
            Forgot your password? Use the email reset link while you still have access to your email.
            If your account uses a passkey and no authenticator app, the reset waits 72 hours.
            If you also lose email access and own the family, use your eligible recovery phrase on the web. If you own a family and nobody else can open its records, the reset may also need your recovery phrase, so keep it safe.
          </p>
        </Callout>
        <p>
          After an email reset or recovery with your phrase, sign in with your new password.
          If two-factor authentication is on, you still need your authenticator or an unused
          two-factor recovery code.
        </p>
        <h2>If you use a passkey and no authenticator app</h2>
        <p>Signing in with your password also needs your passkey, so a stolen password isn't enough. If this device can't use passkeys, sign in on one that can, or reset your password.</p>
        <p>A password reset waits 72 hours before it takes effect. We email you, and Settings → Security shows a notice with a Cancel reset button. To cancel, enter your current password or use a passkey you added before the reset was asked for. Your current password and passkeys keep working until then. When the reset takes effect, every device is signed out and your passkeys are removed.</p>
        <p>Didn't ask for a reset? Use the link in the email, or Cancel reset. Recovery with your recovery phrase doesn't wait.</p>
        {/* Copy twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift. */}
        <h2>If you've lost your recovery phrase</h2>
        <p>If you own a family and nobody else can open its records, a password reset normally needs your recovery phrase. Without it, you may be able to use the 72-hour recovery, if the server runs it and it is switched on for your family.</p>
        <ol>
          <li>Ask for a reset link, and open it on the device you will finish on. If it opens in the browser and you want to use the app, copy the link and paste it on the app's sign-in screen.</li>
          <li>Enter your email and a new password, then choose I don't have my recovery phrase and Start the 72-hour recovery. The password that counts is the one you set when you finish.</li>
          <li>Wait 72 hours. Keep the same browser or app: clearing its data, closing a private window or removing the app can lose the request on that device.</li>
          <li>Open the recovery again (the sign-in page links to it) and set your new password.</li>
        </ol>
        <p>We email a notice with a cancel link. Anyone who opens that link, or who signs in to the account and chooses Cancel recovery in Settings → Security, stops the request. Changing the password or the sign-in email also ends it. Until you finish, your current password and passkeys keep working. When you finish, every device is signed out and your passkeys are removed. Private items and sealed journal entries can't be recovered this way.</p>
        <p>
          Want to see when and how your account was accessed? Check <HelpLink to="/help/audit-log">the
          activity log</HelpLink> in Settings.
        </p>
        <ActionRow>
          <HelpAction to="/settings" variant="outline">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },
  // Copy twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
  {
    slug: "account-security",
    category: "privacy-security",
    title: "Keep your account secure",
    summary: "Add a second way to prove it's you, check your recent activity, and use the link in our security emails if something looks wrong.",
    keywords: ["security", "passkey", "authenticator", "two-factor", "second factor", "recent activity", "sign-in history", "this wasn't me", "new device", "stolen password", "hacked"],
    appRoute: "/settings",
    related: ["recovery-and-access", "audit-log", "change-email"],
    Body: () => (
      <>
        <h2>Add a passkey or authenticator app</h2>
        <p>A password can be stolen. Add a passkey or an authenticator app in Settings → Security so a stolen password isn't enough. Until you do, the app shows a Protect your health records card. Choose Set up to add one, or Not now to hide the card.</p>
        <h2>Recent activity</h2>
        <p>Settings → Security lists your recent sign-ins, failed sign-in attempts and changes to your password, email, passkeys and API keys. Each entry shows the time, the device or browser and the network address. Nobody else in your family can see this list.</p>
        <p>Don't recognise something? Change your password and sign out any device you don't know.</p>
        <h2>The "this wasn't me" link</h2>
        <p>We email you when someone signs in on a new device, when your sign-in email changes, and when a password reset is waiting. Each email has a link to use if it wasn't you. The link works once, for 72 hours, and opens in your browser. Nothing changes until you press Secure my account.</p>
        <ul>
          <li>New device or changed email: everyone is signed out, your API keys are revoked and your current password stops working. If your sign-in email changed after we sent the link, it goes back to the address we sent it to. A passkey or authenticator app added since that email was sent is removed; if one is, a password reset then waits 72 hours. Share links, invitations and emergency access set up from your account since then are ended. Your recovery phrase stops working, so make a new one in Settings → Security. Then we email you a link to set a new password.</li>
          <li>Waiting password reset: the reset is cancelled. Nothing else changes.</li>
        </ul>
        <h2>New devices wait an hour</h2>
        <p>For the first hour after signing in on a new device, some changes aren't available: changing your email, setting up or turning off an authenticator app, getting new two-factor recovery codes, adding or removing a passkey, creating an API key and replacing your recovery phrase. This gives you time to act on the new-device email. You can still change your password.</p>
        <p>A device counts as new again after it has been signed out.</p>
        <h2>Confirming it's you before sharing</h2>
        <p>Before you create a share link, invite someone or connect with another family, you may be asked to confirm it's you with your password or a passkey. After that you won't be asked again for a few minutes.</p>
        <ActionRow>
          <HelpAction to="/settings">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },
  // Three-way twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
  {
    slug: "deleting-your-data",
    category: "privacy-security",
    title: "Deleting your data",
    summary: "Delete a family, leave with a choice of what stays, or close your login; understand the limits and backup window.",
    keywords: ["delete", "erasure", "leave", "close account", "retention", "backup", "privacy"],
    related: ["portable-archive", "close-account", "how-encryption-works"],
    Body: () => (
      <>
        <p>
          Download an export or portable archive from Your data before deleting anything you want to
          keep.
        </p>
        <h2>Delete a family</h2>
        <p>
          On Your data, the family's owner can choose Delete to erase the whole family. Confirm with
          DELETE, your password and your two-factor code if enabled. This cannot be undone.
        </p>
        <p>
          While a family is being deleted, access ends immediately and the status shows "Deleting…".
          It changes to "Deleted" when deletion has completed.
        </p>
        <h2>Leave a family</h2>
        <p>
          Open Settings → Families, or your own profile menu, to leave a family shared with other
          logins. You decide what stays; you do not need an owner's permission.
        </p>
        <ul>
          <li>
            Everything stays with the family — your record becomes a managed record for the family.
          </li>
          <li>
          Only my name stays — your name, photo, relationships, relationship label, sex, birth year and deceased status remain. Your exact date of birth, blood type and date of death are cleared; other health data is deleted.
        </li>
          <li>
          My name and hereditary conditions stay — the same basic profile and records marked hereditary remain; attached documents and other health data are deleted.
        </li>
          <li>
            Nothing stays — remove me completely — your person record, relationships, links and health
            data are deleted from this family.
          </li>
        </ul>
        <p>
          You can also take a copy into a new personal family before removal. Save its recovery
          phrase when it is shown: you see it once.
        </p>
        <p>
          If you are the last owner, choose a new owner. If you are the only login, use Delete this family in Your data instead. Confirm with your password and two-factor code if enabled. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured. They cannot veto your choice.
        </p>
        <h2>Close your account</h2>
        <p>
          The close-account dialog in Settings previews the families that will be erased and lets you choose what stays in each shared family, with a new owner where needed. Families only you used are erased. Your login ends immediately and is deleted after the requested deletions finish, normally within minutes. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice.
        </p>
        <p>
          Your account is closed. Deletion finishes within minutes.
        </p>
        <p>
          Operator erasures and older app versions default to Everything stays with the family in shared families; if you were the only owner, a remaining member is automatically promoted. A completion email is attempted only when email delivery is configured; deletion does not wait for the email.
        </p>
        <h2>While a person is being removed</h2>
        <p>
          Their profile disappears from the member list immediately. During the pending window,
          family-wide lists and individual records may still show their data until the deletion
          sweep finishes.
        </p>
        <h2>What deletion cannot reach</h2>
        <p>
          Copies you downloaded, and emails already sent, aren't affected.
        </p>
        <p>
          Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login.
        </p>
        <h2>Backups</h2>
        <p>
          Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself.
        </p>
        <ActionRow>
          <HelpAction to="/your-data" variant="outline">Open Your data</HelpAction>
          <HelpAction to="/settings" variant="outline">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },
];
