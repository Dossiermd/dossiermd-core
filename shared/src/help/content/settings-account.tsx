import { ApiHelpReference, ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

// Twins: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
export const articles: HelpArticle[] = [
  {
    slug: "units-and-coding",
    category: "settings-account",
    title: "Units and medical coding",
    summary:
      "Set your theme, the medical code system used for conditions, and the units used for food.",
    keywords: [
      "theme",
      "dark mode",
      "light mode",
      "ICD-10",
      "SNOMED",
      "taxonomy",
      "metric",
      "imperial",
      "grams",
      "ounces",
      "appearance",
    ],
    appRoute: "/settings",
    related: ["members-and-seats", "profile-photos"],
    Body: () => (
      <>
        <p>
          A few preferences in <HelpLink to="/settings">Settings</HelpLink> shape how DossierMD
          looks and how it stores the things you record.
        </p>

        <h2>Appearance</h2>
        <p>
          Under <strong>Appearance</strong> you can switch between <strong>Light</strong>,{" "}
          <strong>Dark</strong>, and <strong>System</strong> themes. System follows whatever your
          device is set to, so the app flips automatically at sunset if you have that enabled.
        </p>

        <h2>Medical coding (taxonomy)</h2>
        <p>
          When you pick a condition or allergy from the suggestion list, DossierMD can attach a
          standard code so your records line up with a recognised vocabulary. Choose{" "}
          <strong>ICD-10</strong>, <strong>SNOMED CT</strong>, or <strong>none</strong>. Free text
          remains available with any setting; adding a code is optional.
        </p>
        <Callout kind="note">
          <p>
            This only applies to <strong>new</strong> records you save going forward. Existing
            records keep the code they were saved with; switching does not re-map them.
          </p>
        </Callout>

        <h2>Food units</h2>
        <p>
          The <strong>Food and nutrition units</strong> setting (Metric grams and millilitres, or
          Imperial ounces and fluid ounces) controls only how serving sizes are shown and entered in{" "}
          <HelpLink to="/nutrition">Nutrition</HelpLink>. It is separate from your body units
          (height and weight), which stay on your device. Calories are always kcal and macros are
          always grams.
        </p>

        <ActionRow>
          <HelpAction to="/settings">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },

  {
    slug: "members-and-seats",
    category: "settings-account",
    title: "Members, logins and invites",
    summary:
      "Invite people to sign in to your family, understand managed people versus logins, and read your seat and storage limits.",
    keywords: [
      "invite",
      "login",
      "user",
      "member",
      "managed",
      "seat",
      "quota",
      "storage",
      "role",
      "owner",
      "admin",
    ],
    appRoute: "/users",
    related: ["units-and-coding", "family-tree", "close-account"],
    Body: () => (
      <>
        <p>
          There are two kinds of people in a family. A <strong>managed person</strong> is someone
          you track but who has no login — a child, a parent, a relative whose history you record.
          A <strong>login member</strong> is someone with their own account who can sign in and see
          the family.
        </p>

        <h2>Invite someone to sign in</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/users">Users</HelpLink> and choose <strong>Invite user</strong>{" "}
              (only owners and admins can do this).
            </p>,
            <p>
              Enter their email and pick a role. We'll email them an invite. The invite screen
              tells you whether the email was sent; you can also copy the link to share.
            </p>,
            <p>
              If they are already a managed person in your tree, the invite can let them{" "}
              <strong>claim</strong> that exact person on accept — so all the history you already
              recorded for them stays attached.
            </p>,
          ]}
        </Steps>
        <p>You may be asked to confirm it's you first, with your password or a passkey.</p>
        <p>They'll need a code sent to the invited email address before they can accept.</p>
        <p>Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting.</p>
        <Callout kind="note"><p>One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family.</p></Callout>

        <p>Owner and Admin invitations start with view-only access. An owner must confirm the invited role in Users before the person can make changes. If asked to verify their email address, they need to do that first. Declining the role leaves view-only access. Can edit and View only invitations take effect when accepted.</p>

        <h2>Seats and storage</h2>
        <p>Each family has limits on tracked people, login users and total storage. Plan & limits shows your current usage and allowances, including any operator-set limits. Backup and export remain available on every plan and when billing is off.</p>
        <p>Plan & limits shows whether billing is available for your account. Where it is not, your server's operator sets the limits.</p>
        <p>
          Removing a login does not delete their records — that person becomes managed again and
          can be re-invited later. Their private journal stays private — nobody here can open it
          unless they rejoin with the same account.
        </p>

        <ActionRow>
          <HelpAction to="/plan">Plan &amp; limits</HelpAction>
          <HelpAction to="/users">Manage users</HelpAction>
          <HelpAction to="/people" intent="add-person" variant="outline">
            Add a person
          </HelpAction>
        </ActionRow>
      </>
    ),
  },

  {
    slug: "profile-photos",
    category: "settings-account",
    title: "Profile photos and avatars",
    summary:
      "Upload an encrypted profile photo, or use the generated initials avatar.",
    keywords: [
      "photo",
      "avatar",
      "picture",
      "initials",
      "encrypted",
      "profile",
      "image",
    ],
    appRoute: "/people",
    related: ["members-and-seats", "family-tree"],
    Body: () => (
      <>
        <p>
          Every person can have a profile photo. It is treated like the rest of your health data:
          the image itself is <strong>encrypted at rest</strong> under your family key, and only a
          tiny flag (that a photo exists) is stored in the clear so the app can show an avatar
          without unlocking anything.
        </p>

        <h2>Add or change a photo</h2>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/people">People</HelpLink> and click the person to open their
              page.
            </p>,
            <p>Use the avatar at the top of their profile to upload an image.</p>,
            <p>
              The new photo appears immediately, everywhere that person is shown — the people list,
              both tree views, their page, and the account menu.
            </p>,
          ]}
        </Steps>

        <h2>The generated avatar</h2>
        <p>
          Until you upload a photo, DossierMD shows the person's{" "}
          <strong>initials</strong> on a soft gradient. The colour is derived from their name, so
          the same person looks identical on every screen and even across the web and Android apps.
        </p>

        <Callout kind="tip">
          <p>
            A profile photo is optional. If you prefer not to upload one, the initials avatar
            remains available.
          </p>
        </Callout>

        <ActionRow>
          <HelpAction to="/people">Open People</HelpAction>
        </ActionRow>
      </>
    ),
  },

  // Three-way twin: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
  {
    slug: "change-email",
    category: "settings-account",
    title: "Verify or change your email",
    summary: "Check your email verification status and confirm a new sign-in address.",
    keywords: ["email", "verify", "verified", "unverified", "change email", "sign in", "code"],
    appRoute: "/settings",
    Body: () => (
      <>
        <p>Open Settings → Security to verify or change your sign-in email.</p>
        <h2>Verify your email</h2>
        <p>
          Verified means you have confirmed your email address. Unverified means you still need to
          confirm it.
        </p>
        <p>If your email shows Unverified, tap Verify and enter the code we send.</p>
        <p>Accounts created through an invitation are verified when you confirm the invitation code.</p>
        <h2>Changing your email</h2>
        <p>Choose Change email and enter the new address and your current password.</p>
        <p>
          We email a code to the new address if the address can be used. Your sign-in email changes
          only once you enter it (or open the link). After that you sign in again with the new address,
          and we let the old address know.
        </p>
        <p>
          To stop a change you haven't confirmed yet, choose Cancel change. The code and link then stop
          working.
        </p>
        <p>We also send the old address a link that undoes the change for 72 hours.</p>
        <p>If you signed in on a new device, you can change your email one hour after that.</p>
        <ActionRow>
          <HelpAction to="/settings">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },

  {
    slug: "close-account",
    category: "settings-account",
    title: "Close your account",
    summary:
      "Review the families that will be erased and choose what stays in each shared family before your login is deleted.",
    keywords: [
      "close",
      "delete account",
      "erasure",
      "shared",
      "retention",
      "preview",
      "leave",
      "sign out forever",
    ],
    appRoute: "/settings",
    related: ["deleting-your-data", "portable-archive", "own-account-move-out"],
    Body: () => (
      <>
        <p>
          You can close your account from the bottom of Settings. Closing ends your login immediately.
          When closure completes, your login and credentials are deleted.
        </p>
        <Callout kind="warning">
          <p>
            Closing an account cannot be undone. Download an export or portable archive from Your data
            before closing if you want to keep a copy.
          </p>
        </Callout>
        <h2>Review before closing</h2>
        <p>
          Before you confirm, the dialog shows a preview of the families that will be erased and the families shared with other logins. You also choose Leave shared copies in place or Revoke everything I shared for copies you shared with connected families. Shares from a family only you used are removed when that family is erased, regardless of this choice.
        </p>
        <p>
          Families where you are the only login are erased. For each family shared with other logins,
          choose what stays:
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
            Nothing stays — remove me completely — your person record, relationships, links and health data
            are deleted from this family.
          </li>
        </ul>
        <p>
          If you are the last owner of a shared family, use its new-owner picker to choose a remaining member to take over. For a claimed person, remaining owners get an in-app notice except for Nothing stays; email is sent for data-removing choices when delivery is configured.
        </p>
        <p>
          Confirm the closure. Your password and two-factor code, if enabled, are required for every account closure.
        </p>
        <h2>After closing</h2>
        <p>
          Your account is closed. Deletion finishes within minutes.
        </p>
        <p>
          Your login is deleted after the requested family and person deletions finish. A completion email
          is attempted only when email delivery is configured; deletion does not wait for the email.
        </p>
        <p>
          Operator erasures and older app versions default to Everything stays with the family in shared families. If you were the only owner, an active remaining member is automatically promoted: an admin first, then a member, then a viewer, longest-standing within each role.
        </p>
        <h2>What closure cannot reach</h2>
        <p>
          Copies you downloaded, and emails already sent, aren't affected.
        </p>
        <p>
          Copies already decrypted by share recipients and other families' independent copies of your history are not removed. Other family members' phones may retain offline snapshots until their next successful account refresh; downloaded files and temporary previews may last until sign-out. Ask your server's operator about those records or a person who has no login.
        </p>
        <p>
          Your server's operator decides how long its backups are kept. Erased families cannot be restored, and recorded deletions are reapplied with the recorded retention choice before a restored database is opened to traffic. This window does not delete files you downloaded yourself.
        </p>
        <Callout kind="note">
          <p>
            If you want to keep your login, leave a shared family and choose whether to take a copy into a
            new personal family instead of closing your account.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/settings" variant="outline">Open Settings</HelpAction>
        </ActionRow>
      </>
    ),
  },

  {
    slug: "admin-panel",
    category: "settings-account",
    title: "Operator console",
    summary:
      "The operator console is a separate app for site administration, with its own login.",
    keywords: [
      "admin",
      "operator",
      "console",
      "feature flags",
      "site admin",
      "audit",
      "import",
      "food",
      "ICD-10",
      "SNOMED",
    ],
    related: ["members-and-seats", "units-and-coding"],
    Body: () => (
      <>
        <p>
          Site administration is for the person who <strong>runs this instance</strong> — the
          operator. The <strong>operator console</strong> is a separate app with its own URL,
          accounts and sessions. A patient login does not provide access to the console.
        </p>

        <h2>What the console can do</h2>
        <ul>
          <li>
            <strong>Instance stats</strong> — totals across the server: accounts, operators, tracked
            people, documents, storage used, and audit events.
          </li>
          <li>
            <strong>Patient user directory</strong> — activate or deactivate any login (which ends
            its sessions immediately).
          </li>
          <li>
            <strong>Feature flags</strong> — switch product features on or off across the patient apps
            for everyone, a specific set of users/families, or a set of countries.
          </li>
          <li>
            <strong>Operator accounts</strong> — manage who can sign in to the console and at what
            role (super-admin / admin / support).
          </li>
          <li>
            <strong>Global audit log</strong> — every privileged action across all families plus
            system and operator events.
          </li>
          <li>
            <strong>Bulk imports</strong> — load full food databases (Open Food Facts, USDA) and the
            complete <strong>ICD-10</strong> and <strong>SNOMED CT</strong> code sets, so search runs
            locally with no external lookups at request time.
          </li>
        </ul>

        <Callout kind="note">
          <p>
            To create the first operator, the operator runs the <code>dossiermd create-admin</code>{" "}
            CLI command, then signs in to the console. Everything done there is recorded in the audit log.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "using-the-api",
    category: "settings-account",
    title: "Using the DossierMD API",
    summary:
      "Connect your own scripts or other software with API keys — what keys can do, how to create one safely, and how to revoke it.",
    keywords: [
      "api",
      "api key",
      "developer",
      "token",
      "script",
      "integration",
      "curl",
      "programmatic",
      "revoke",
    ],
    appRoute: "/developer",
    Body: () => (
      <>
        <p>
          The developer API lets software <em>you</em> choose — a backup script, a spreadsheet
          exporter, a smart-scale bridge — read or add data in your family, using an{" "}
          <strong>API key</strong> instead of your password.
        </p>
        <Callout kind="note">
          <p>
            <strong>API keys are optional.</strong> You need one only when connecting your own
            scripts or third-party tools.
          </p>
        </Callout>

        <h2>Creating a key</h2>
        <p>Creating a key asks for your current password and, if two-factor authentication is on, a code from your app or a recovery code.</p>
        <p>If you signed in on a new device, you can create a key one hour after that.</p>
        <p>On Android or iOS, open Settings → Advanced → API keys instead.</p>
        <Steps>
          <p>
            Open <HelpLink to="/developer">Settings → Advanced → Developer</HelpLink> and choose{" "}
            <strong>Create API key</strong>.
          </p>
          <p>
            Name it after what will use it (for example <em>"Weight-tracking script"</em>) and
            pick its access. <strong>Read only</strong> is the recommended default — it can look
            at data but never change it. Only grant <strong>Read &amp; write</strong> (or specific
            permissions under Custom) if the tool needs to add entries.
          </p>
          <p>
            Copy the key when it is shown. <strong>It appears exactly once</strong> — after you
            close the dialog it can never be viewed again (only replaced with a new key).
          </p>
        </Steps>
        <p>
          Keys expire after 90 days by default (changeable under Advanced options) — a safety net
          for keys you forget about. An expired or revoked key simply stops working; the data it
          accessed is untouched.
        </p>

        <h2>Using it</h2>
        <p>
          Send the key as a bearer token to the <code>/api/v1</code> endpoints.
        </p>
        {/* Copy twin: Android HelpContent.kt ↔ iOS HelpContentB.swift. */}
        <p>
          The <ApiHelpReference /> is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/.
        </p>
        <p>A quick test:</p>
        <pre>
          <code>{'curl -H "Authorization: Bearer dmk_..." https://YOUR-SERVER/api/v1/whoami'}</code>
        </pre>

        <h2>Staying safe</h2>
        <p>{"Treat a key like a password: it grants exactly the access you chose, to your family's data, until it expires or you revoke it. Revoke a key in Settings → Advanced → Developer on the web, or Settings → Advanced → API keys on Android or iOS, and it stops working immediately. You can also check each key's recent request count there. Password change, password reset, account recovery, email change and account closure revoke every API key automatically. \"Sign out everywhere\" keeps API keys active; revoke them in those settings."}</p>
        {/* The same sweep ends AI-assistant connections. Copy twin: Android
            HelpContent.kt ↔ iOS HelpContentB.swift. */}
        <p>{"The same events disconnect every AI assistant as well. \"Sign out everywhere\" leaves AI assistants connected too."}</p>
        <p>A password reset that has to wait revokes keys only when it takes effect.</p>
        <ActionRow>
          <HelpAction to="/developer">Open developer settings</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "ai-assistants",
    category: "settings-account",
    title: "AI assistants",
    summary:
      "Connect Claude or ChatGPT to your family's records: what it can see, how adding entries works, and how to disconnect.",
    keywords: ["ai", "assistant", "claude", "chatgpt", "mcp", "connector", "chatbot", "token"],
    appRoute: "/ai-assistants",
    related: ["using-the-api"],
    // Copy twin (2026-11-12): Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
    Body: () => (
      <>
        <p>
          An AI assistant such as Claude or ChatGPT can read your family's health records and
          answer questions about them. If you allow it, it can also add readings, doses and calendar
          entries. Connect one from{" "}
          <HelpLink to="/ai-assistants">Settings → Advanced → AI assistants</HelpLink>. If you don't
          see it there, it is switched off on your server.
        </p>

        <h2>Connect Claude or ChatGPT</h2>
        <Steps>
          <p>Copy the connection address from the AI assistants page.</p>
          <p>In Claude or ChatGPT, add a custom connector and paste the address.</p>
          <p>
            DossierMD opens and asks you to sign in if you aren't already. Pick the family and choose{" "}
            <strong>Read only</strong> or <strong>Read and add entries</strong>. Read only is chosen
            for you.
          </p>
          <p>
            Select <strong>Allow</strong>, and you're sent back to the assistant.
          </p>
        </Steps>

        <h2>Connect Claude on your computer</h2>
        <p>
          Claude on your computer connects with a token instead of signing in. On the AI assistants
          page, select <strong>Create a token</strong>, give it a name, and choose its access and
          when it expires. The token is shown once, with a ready-made command and a ready-made
          settings block to copy. The settings block runs the small DossierMD bridge script
          (dossiermd_mcp_bridge.py): save the script on your computer and put its location in the
          settings block. Treat a token like a password.
        </p>

        <h2>What an assistant can see</h2>
        <p>
          An assistant can read the people in the family you connected and their measurements, lab
          results, conditions and other records, medications, calendar, sleep and exercise, and the
          names of their documents (not what's inside them). Private items are never shared. Cycle
          tracking, the journal, genetics and insurance are not available to assistants in this
          version.
        </p>

        <h2>Adding entries</h2>
        <p>
          With Read and add entries, an assistant can add one reading, one dose or one calendar
          entry at a time. It shows you exactly what it wants to add first, and adds nothing until
          you confirm. It can't change or delete anything. Readings it adds are labelled Assistant,
          with the assistant's name. Doses and calendar entries it adds carry no such label, so
          they look like ones you added yourself. If you can only view a family's records, an
          assistant you connect can only read.
        </p>

        <h2>Where your data goes</h2>
        <p>
          Before you allow an assistant, DossierMD shows where your data will be sent, for example
          claude.ai. That is the address of the service the assistant runs on: everything the
          assistant reads goes there. On the AI assistants page, a connection may say "Data goes
          to" followed by that address. Once your data is there, that service's own terms apply to
          it, and DossierMD can't take it back.
        </p>

        <h2>Disconnecting</h2>
        <p>
          Select <strong>Disconnect</strong> next to a connection on the AI assistants page and it
          stops working at once. If you sign in to the same assistant more than once, each sign-in
          is its own connection with its own access: disconnect the ones you no longer use. A token
          also stops when it expires. Changing or resetting your password, account recovery,
          changing your email address and closing your account disconnect every assistant
          automatically. "Sign out everywhere" doesn't: disconnect them on the AI assistants page.
        </p>
        <ActionRow>
          <HelpAction to="/ai-assistants">Open AI assistants</HelpAction>
        </ActionRow>
      </>
    ),
  },
];
