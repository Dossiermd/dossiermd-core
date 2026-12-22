import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "connect-families",
    category: "sharing",
    title: "Connect with another family",
    summary:
      "Link two separate families through two-sided consent so you can build a shared health tree without ever sharing keys.",
    keywords: ["connect", "connection", "relative", "family", "request", "consent", "link units"],
    appRoute: "/connections",
    related: ["link-relatives", "auto-share"],
    Body: () => (
      <>
        <p>
          Your family and a relative's family are <strong>separate, independently encrypted</strong>{" "}
          units. Connecting them lets you build a combined family tree and, optionally, exchange
          hereditary awareness — but the two families <strong>never share encryption keys</strong>.
          Nobody can read the other family's health records just because you are connected.
        </p>
        <h2>What connecting shows</h2>
        <p>
          Connecting shares no health records. Once the request is accepted, owners and admins in
          each family can see the other family's list of people — names, sex, birth year, whether
          they have died, and who holds the account — so relatives can be matched. Either family
          can disconnect later, but what has already been seen can't be taken back.
        </p>
        {/* Connection-code lifecycle/share copy twins: Android ui/help/HelpContent.kt ↔
            iOS Help/HelpContentB.swift. Frozen share sentence: connection_codes_v1.json. */}
        <h2>How to connect</h2>
        <p>
          An owner or admin can create a connection code on the Connections page. It expires after 30 days. Replacing it or stopping sharing makes it stop working immediately. Existing connections and requests stay in place.
        </p>
        <p>Share this code with a relative. It lets them request a connection. You still choose whether to accept.
        </p>
        <Steps>
          {[
            <p>
              Open <HelpLink to="/connections">Connections</HelpLink>, create a code and copy it,
              or ask your relative for theirs.
            </p>,
            <p>Paste, scan or type the relative's code and send a connection request.</p>,
            <p>
              The other family sees the request and <strong>accepts</strong> (or rejects) it. Once
              accepted, the connection is live.
            </p>,
          ]}
        </Steps>
        <p>You may be asked to confirm it's you first, with your password or a passkey.</p>
        <Callout kind="note">
          <p>
            A connection links the two families, but it does not yet say <em>who is who</em>. The
            next step is to <HelpLink to="/help/link-relatives">link relatives across families</HelpLink>{" "}
            so the shared tree can appear.
          </p>
        </Callout>
        <p>
          Either side can <strong>disconnect</strong> at any time. You choose, separately, whether
          their people stay in your tree and whether to take back the records you shared with them;
          records they shared with you stay until they take them back. Any emergency access between
          the two families ends in both directions.
        </p>
        <ActionRow>
          <HelpAction to="/connections">Open Connections</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "link-relatives",
    category: "sharing",
    title: "Link relatives across families",
    summary:
      "Once connected, confirm which person in your tree is the same person in theirs so the combined family tree appears.",
    keywords: ["link", "relative", "member link", "tree", "identity", "confirm", "match"],
    appRoute: "/connections",
    related: ["connect-families", "auto-share"],
    Body: () => (
      <>
        <p>
          After two families are <HelpLink to="/help/connect-families">connected</HelpLink>, you tell
          the app which people are the <strong>same person</strong> across both trees. For example,
          your "Brother" entry and your brother's own "self" entry in his family are one and the same.
          This is what merges the two trees into one shared view.
        </p>
        <h2>What linking shows</h2>
        <p>
          While your families are linked, your family tree shows everyone in their family — names,
          sex, birth year, whether they've died and how they're related — and everyone with access
          to their family sees everyone in yours. From families linked only through them, you see
          just the close blood relatives of people in your family, and families that their family is
          linked with, now or later, see the people in yours who are their close blood relatives.
          After linking, a condition recorded for someone can be shared automatically with a linked
          family that holds a blood relative of theirs. By default this covers only hereditary
          conditions and only a parent, child or sibling; the recording family's sharing settings can
          turn it off, or extend it to more distant relatives and to other records. Records marked
          private are never shared. Very large networks show the closest linked families first.
        </p>
        <h2>Linking is two-sided</h2>
        <Steps>
          {[
            <p>
              On the <HelpLink to="/connections">Connections</HelpLink> page, open the accepted
              connection and find the "Linked people" panel.
            </p>,
            <p>
              Propose a link: pick one of your people, and the likely match on the other side (the app
              suggests one by name).
            </p>,
            <p>
              The other family gets a notification and <strong>confirms</strong> with their matching
              person. Once both sides agree, the link is set.
            </p>,
          ]}
        </Steps>
        <p>
          If the relative you need isn't in your tree yet, you can add them inline while linking. After
          two or more families are linked, the combined family tree appears as a single connected view.
        </p>
        <Callout kind="tip">
          <p>
            Confirmed links are also the gate for hereditary awareness: a link tells the app which
            people are blood relatives across families, which unblocks{" "}
            <HelpLink to="/help/auto-share">automatic family-history sharing</HelpLink> between the
            right people.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/connections">Open Connections</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "share-document",
    category: "sharing",
    title: "Share a document with a doctor",
    summary:
      "Create a temporary, password-protected link to a document that a doctor can open without an account.",
    keywords: ["document", "share link", "doctor", "physician", "password", "email", "revoke", "temporary"],
    appRoute: "/documents",
    related: ["physician-report", "connect-families"],
    Body: () => (
      <>
        <p>
          You can create a temporary link to any single document (a scan, a lab PDF, a report) that a
          doctor can open <strong>without a DossierMD account</strong>. The file is decrypted only
          when the link is opened, every access is logged, and you can revoke the link at any time.
        </p>
        <h2>Create a link</h2>
        <Steps>
          {[
            <p>
              On <HelpLink to="/documents">Documents</HelpLink>, click the share icon on the document's
              row.
            </p>,
            <p>Choose how long the link should stay valid (1 to 90 days).</p>,
            <p>
              Optionally enter the recipient's email — the app will <strong>email them the link</strong>{" "}
              directly. The email does not include the password; give it to them by a text or a call.
            </p>,
            <p>Create the link, then copy the link (and password) for your own records.</p>,
          ]}
        </Steps>
        <p>You may be asked to confirm it's you first, with your password or a passkey.</p>
        <Callout kind="warning">
          <p>
            Links are <strong>password-protected by default</strong>: a one-time password is generated
            that the recipient must enter to open the link — a second layer beyond the unguessable URL.
            The password is shown <strong>only once</strong> at creation, so copy it
            right away and give it to the recipient by a text or a call.
          </p>
        </Callout>
        <p>
          Each document lists its active links with view counts, and a <strong>revoke</strong> button.
          A revoked or expired link stops working immediately. To share a person's broader profile
          rather than one file, use a{" "}
          <HelpLink to="/help/physician-report">health report link</HelpLink> instead.
        </p>
        <ActionRow>
          <HelpAction to="/documents" intent="upload-document">
            Go to Documents
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "physician-report",
    category: "sharing",
    title: "Share a health report with a physician",
    summary:
      "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page.",
    keywords: ["report", "physician", "doctor", "share", "share with doctor", "doctor report", "sections", "records", "labs", "hereditary", "password", "relative", "name", "anonymise", "anonymize", "pseudonymise", "third party", "privacy", "gdpr"],
    appRoute: "/people",
    related: ["share-document", "connect-families"],
    Body: () => (
      <>
        <p>
          A report link shares an <strong>assembled, read-only summary</strong> of one person's
          profile with a doctor — and you decide exactly what they see. Like document links, it opens
          in the browser with <strong>no account needed</strong>, and you can revoke it anytime.
        </p>
        <h2>Pick what to include</h2>
        <p>
          When you create the link you choose which sections appear: <strong>profile</strong>,{" "}
          <strong>records</strong>, <strong>measurements</strong>, <strong>labs</strong>,{" "}
          <strong>hereditary</strong> risk, <strong>supplements</strong>, and{" "}
          <strong>documents</strong> (document titles and dates only — to share a file itself, hand
          out a <HelpLink to="/help/share-document">document share link</HelpLink>). Leaving everything
          selected shares the full report.
        </p>
        <h2>Share with a doctor</h2>
        <p>
          Start from any of three places: Reports, Sharing &amp; access, or a person's page. Each one
          opens the same "Share with a doctor" steps.
        </p>
        <Steps>
          {[
            <p>Person: choose who the report is about.</p>,
            <p>Sections: tick what to include, and set how long the link stays valid.</p>,
            <p>Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.</p>,
            <p>
              Delivery: create a protected link, print or save a PDF, or email the link to a care-team
              contact.
            </p>,
          ]}
        </Steps>
        <p>
          The email contains the link only. Send the password separately, by a text or a call.
        </p>
        <p>
          The Android and iOS apps can't review and share a report yet. Use the web app to review and
          share it; you can still manage existing links in the apps.
        </p>
        <p>You may be asked to confirm it's you first, with your password or a passkey.</p>
        <Callout kind="warning">
          <p>
            Report links are <strong>password-protected by default</strong>, and the password is shown
            <strong> only once</strong>. Copy it before you close the
            dialog, then give it to the recipient by a text or a call. The email does not include it.
          </p>
        </Callout>
        <h2>The hereditary section shares your relatives' data</h2>
        <p>
          The <strong>hereditary risk</strong> section is different from the rest of the report: it is
          not about the patient, it is about their <strong>blood relatives</strong> — conditions you
          recorded for a parent, sibling, grandparent, and so on. When you include it, you are sharing
          a <strong>third party's health information</strong> with a clinician, on their behalf.
        </p>
        <p>
          To minimise that, DossierMD <strong>drops relatives' names</strong> from the shared report.
          A doctor sees the <em>relationship</em> and the condition (for example "Brother · Type 2
          diabetes, onset 2019") but not who the brother is — the name carries no clinical value, since
          family history is meaningful by relationship, condition, and age of onset, not by identity.
        </p>
        <Callout kind="note">
          <p>
            <strong>Removing names does not anonymise family history.</strong>{" "}
            Relationships and conditions may still identify a relative to someone who knows your
            family. For example, "Brother has Huntington's" can identify the brother in a family
            with one sibling. Removing names reduces the information shared, but the relationships
            that make family history useful can still reveal identity.
          </p>
        </Callout>
        <p>
          Consider your relatives' <strong>consent and the scope of what you share</strong>. The
          hereditary section is <strong>opt-in</strong> — it is included only if you tick it — and the
          review reminds you that you are sharing on your relatives' behalf. As with every share, the
          link is short-lived, password-protected, and fully audited, and conditions a relative marked
          as private (excluded from processing) never leave. Only include the hereditary section when
          it is clinically relevant and you are comfortable sharing that family information.
        </p>
        <h2>Four kinds of access</h2>
        <ul>
          <li>Reports: Choose parts of one person’s record to show a doctor, as a protected link or a printed copy.</li>
          <li>Connections: Connect separate family accounts to share the records and family-history details you choose.</li>
          <li>Users and logins: Give someone their own sign-in to this family’s records, with the role you choose.</li>
          <li>Scheduled reports: Send a fresh protected report link automatically; each link remains active until it expires or you revoke it.</li>
        </ul>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">
            Go to People
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "auto-share",
    category: "sharing",
    title: "Automatic family-history sharing",
    summary:
      "Understand when hereditary records are shared with connected families and how family-history alerts work.",
    keywords: ["auto-share", "hereditary", "family history", "nudge", "alert", "settings", "policy", "first-degree"],
    appRoute: "/settings",
    related: ["connect-families", "link-relatives", "share-document"],
    Body: () => (
      <>
        <p>
          When a condition is marked as <strong>hereditary</strong>, DossierMD can share its record
          with connected families that contain close blood relatives. The default policy enables
          sharing of hereditary records with <strong>first-degree relatives</strong>, but nothing
          is shared until a connection is accepted and the relevant people are confirmed as linked.
          Review or change the policy in <HelpLink to="/settings">Settings</HelpLink> before linking families.
        </p>
        <h2>What it does</h2>
        <p>
          Automatic sharing creates a shared copy of an eligible record, so the receiving family
          can read its condition details. Private or processing-excluded records are never
          automatically shared. Separately, family-history alerts can notify first-degree relatives
          to consider discussing their history with a doctor. The alert itself is generic; condition
          details are available only if the record has also been shared.
        </p>
        <h2>When alerts are sent</h2>
        <p>A family-history alert requires all of the following:</p>
        <ul>
          <li>
            The two families have an <strong>accepted connection</strong> (see{" "}
            <HelpLink to="/help/connect-families">Connect with another family</HelpLink>).
          </li>
          <li>
            The relative is a <strong>confirmed link</strong> across families (see{" "}
            <HelpLink to="/help/link-relatives">Link relatives across families</HelpLink>).
          </li>
          <li>
            They are a <strong>first-degree</strong> blood relative — spouses and in-laws are excluded.
          </li>
          <li>
            They have <strong>opted in</strong> to family-history alerts (on by default, toggleable in
            their own Settings).
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Awareness alerts are separate from sharing actual data. To send a doctor a real file or
            summary, use a <HelpLink to="/help/share-document">document link</HelpLink> or a{" "}
            <HelpLink to="/help/physician-report">physician report link</HelpLink>.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/settings" variant="outline">
            Open Settings
          </HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "break-glass",
    category: "sharing",
    title: "Break-glass emergency access",
    summary: "Let a connected family request an emergency copy of your profile — with a veto window you control.",
    keywords: ["break glass", "emergency", "break-glass", "incapacitated", "next of kin", "veto", "emergency access"],
    appRoute: "/connections",
    related: ["connect-families", "physician-report"],
    Body: () => (
      <>
        <p>
          Break-glass provides delayed emergency access through your{" "}
          <HelpLink to="/connections">connections</HelpLink>. You pre-authorise a connected
          family to request an emergency copy of a person's profile if you can't respond — and
          you choose the family, the sections they can receive, and a veto window
          before anything is released.
        </p>
        <Steps>
          {[
            <p>
              On an accepted connection, under <strong>Emergency access</strong>, press{" "}
              <strong>Grant</strong>.
            </p>,
            <p>
              Pick whose profile, which sections, a <strong>veto window</strong> (how long you
              have to decline a request), and how long the released link stays valid.
            </p>,
            <p>
              Optionally turn on <strong>Include private items</strong> — otherwise records and
              documents you marked private stay out of the emergency report.
            </p>,
          ]}
        </Steps>
        <p>
          When the other family requests access, you're notified and can <strong>decline</strong>{" "}
          during the window. If you don't, an emergency report link is created and shared with
          them, and the whole exchange — request, veto, release — is recorded in your activity
          log. You can revoke a grant, or the released link, at any time.
        </p>
        <p>
          Only an owner or admin of the requesting family can ask for emergency access or receive
          the released link. If that link gets lost, they can get a new one while your grant is
          active and you haven't revoked or narrowed it — the old link stops working and the expiry
          doesn't change. Disconnecting the two families ends emergency access in both directions:
          released links stop working.
        </p>
        <p>
          Changing a grant after a link was released: taking out a section, or turning off{" "}
          <strong>Include private items</strong>, also ends a released link that included them —
          you're asked first. Adding sections or changing the veto window leaves the link as it
          is. The other family's request history keeps showing what was actually released.
        </p>
        <Callout kind="note">
          <p>
            Access requires a grant you created in
            advance, and <strong>genetic data is never included</strong> in an emergency report,
            even with "include private" on.
          </p>
        </Callout>
      </>
    ),
  },
];
