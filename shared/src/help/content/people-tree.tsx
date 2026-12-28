import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "add-a-person",
    category: "people-tree",
    title: "Add a person",
    summary: "Add yourself and relatives, and relate each new person to anyone already in your family.",
    keywords: ["add", "person", "relative", "member", "new person", "family member", "father", "mother"],
    appRoute: "/people",
    related: ["family-tree", "relationships", "managed-vs-login", "own-account-move-out"],
    Body: () => (
      <>
        <p>
          Almost everything in DossierMD attaches to a <strong>person</strong> — you, a child, or a
          relative. Add yourself first, then anyone whose health or family history you want to track.
          A relative does not need an account; you can record their conditions, medications and
          allergies on their behalf.
        </p>
        <h2>Relate them to anyone</h2>
        <p>
          When you add someone, you say how they relate to a member you already have — and it does not
          have to be you. The dialog reads "<strong>[relation] of [member]</strong>", so you can add a{" "}
          <strong>Father of your partner</strong> just as easily as a parent of your own. The person
          and the relationship edge are created together.
        </p>
        <p>
          Don't know a relative's date of birth? Choose <strong>Unknown</strong> — age-based
          features stay off for them until you add it.
        </p>
        <h2>Gendered terms pre-fill sex</h2>
        <p>
          Choosing a gendered term sets the person's sex at birth for you — <strong>Father</strong>{" "}
          fills in male, <strong>Sister</strong> fills in female, and so on. It is just a starting
          guess, so you can change it before saving.
        </p>
        <Callout kind="tip">
          <p>
            Only <strong>parent</strong>, <strong>sibling</strong> and <strong>partner</strong> are
            real connections in the tree. You express indirect relations by relating to the right
            person: a grandmother is the "Mother of one of your parents", and an aunt is the "Sister of
            a parent". Add the in-between person first if they are not there yet.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">Add a person</HelpAction>
          <HelpLink to="/people">Go to People and tree</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "family-tree",
    category: "people-tree",
    title: "Your family tree",
    summary: "View your relatives as a graph or an accessible list, labelled by their relationship to you.",
    keywords: ["tree", "family tree", "graph", "diagram", "generations", "kinship", "relatives", "view"],
    appRoute: "/people",
    related: ["add-a-person", "relationships", "managed-vs-login"],
    Body: () => (
      <>
        <p>
          On the <HelpLink to="/people">People and tree</HelpLink> page, the <strong>Tree</strong> tab
          opens by default. It shows everyone you have added and how they connect.
        </p>
        <h2>Two ways to look</h2>
        <ul>
          <li>
            <strong>Graph.</strong> A classic family-tree diagram. Partners sit side by side with a
            marriage line. Children of both partners descend from the couple; a child recorded with
            only one parent descends from that parent.
          </li>
          <li>
            <strong>List.</strong> An accessible view: blood relatives grouped by how closely they're
            related to you, then other family (partners, in-laws, step-relatives), then anyone not
            yet connected. Every name opens that person's page.
          </li>
        </ul>
        <p>Toggle between the two with the control above the tree.</p>
        <h2>Labelled by relationship</h2>
        <p>
          Each node is labelled by its <strong>derived kinship</strong> to you — Father, Daughter,
          Grandfather, Aunt, even Father-in-law — worked out from the connections you have drawn, not
          from a label typed at creation time. Half and adopted relations are reflected too.
        </p>
        <p>
          The diagram lays people out by <strong>generation</strong>, one row per level: your parents
          above you, grandparents above them, your children below. <strong>Click any person</strong> to
          open their page, where their records, measurements, documents and relationships live.
        </p>
        <ActionRow>
          <HelpLink to="/people">Open your tree</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "relationships",
    category: "people-tree",
    title: "Edit relationships",
    summary: "Add, remove and refine a person's connections — including half-siblings and adopted relatives.",
    keywords: ["relationship", "edit", "parent", "child", "sibling", "partner", "half-sibling", "adopted", "step", "biological"],
    appRoute: "/people",
    related: ["add-a-person", "family-tree", "managed-vs-login"],
    Body: () => (
      <>
        <p>
          Open anyone's page from the tree and find the <strong>Relationships</strong> card. It lists
          that person's connections from <em>their</em> point of view — Parent, Child, Partner and
          Sibling — and lets you add or remove them. This is the place to fix a connection drawn the
          wrong way, or to flesh out a branch later.
        </p>
        <p>
          Removing a link asks you to confirm first. If two siblings are also recorded as children
          of the same parents, they still count as siblings until those parent links go too — the
          confirmation lists them so you can remove the wrong ones.
        </p>
        <Steps>{[
          <p>Open a person's page from the <HelpLink to="/people">tree</HelpLink> or people list.</p>,
          <p>On the Relationships card, choose Parent, Child, Partner or Sibling and pick the other person.</p>,
          <p>Save — the tree updates immediately for everyone in your family.</p>,
        ]}</Steps>
        <h2>Half-siblings</h2>
        <p>
          When you add a sibling, a "<strong>share parents</strong>" option is on by default, which
          puts them under the same parents as a full sibling. Turn it <strong>off</strong> to record a{" "}
          <strong>half-sibling</strong> instead — they share only one parent, and the tree labels them
          accordingly.
        </p>
        <h2>Adopted and step relatives</h2>
        <p>
          A parent or sibling edge has a "<strong>Biological relative</strong>" toggle (on by default).
          Turn it off for an <strong>adopted</strong> or step relationship: the person still appears in
          the tree and is shown as "Adopted …", but no hereditary risk travels along that link.
        </p>
        <Callout kind="note">
          <p>
            These choices change <strong>hereditary reach</strong>. Full blood relatives carry
            condition risk between them; half-relatives count as blood but share fewer ancestors, and
            non-biological relatives carry none. That is what keeps your{" "}
            <HelpLink to="/family-history">family history</HelpLink> accurate.
          </p>
        </Callout>
      </>
    ),
  },
  {
    slug: "managed-vs-login",
    category: "people-tree",
    title: "Managed people vs. logins",
    summary: "Most relatives are managed by you; invite one to claim their own profile when they want an account.",
    keywords: ["managed", "login", "invite", "claim", "child", "grandparent", "account", "user", "carer"],
    appRoute: "/people",
    related: ["add-a-person", "relationships", "family-tree", "own-account-move-out"],
    Body: () => (
      <>
        <p>
          People in your family come in two kinds. Knowing the difference helps you decide who needs an
          account and who you simply track.
        </p>
        <h2>Managed people</h2>
        <p>
          A <strong>managed person</strong> has <strong>no login</strong> — a young child, a
          grandparent, or any relative you record on behalf of. You add them, fill in their history,
          and manage everything for them. Most people in a tree are managed, and that is completely
          fine; they never need to sign in.
        </p>
        <h2>People with a login</h2>
        <p>
          Someone with a <strong>login</strong> signs in and sees the family themselves. If a managed
          relative later wants their own account, you can <strong>invite them to claim their exact
          profile</strong>. When they accept, the person you already created becomes theirs — so every
          measurement, record and document you logged for them carries straight over, with nothing
          re-entered. Logins are for adults: if their recorded date or year of birth shows they're
          under 18, you can invite them once they turn 18.
        </p>
        <Callout kind="note">
          <p>
            One account belongs to exactly <strong>one family</strong>. An invited relative joins{" "}
            <em>your</em> family as their only one, rather than juggling several. To link two separate
            households' trees instead, see{" "}
            <HelpLink to="/help/connect-families">connecting families</HelpLink>.
          </p>
        </Callout>
        <ActionRow>
          <HelpAction to="/people" intent="add-person">Add a person</HelpAction>
          <HelpLink to="/people">Manage your people</HelpLink>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "own-account-move-out",
    category: "people-tree",
    title: "Move out to your own account",
    summary: "A grown child or anyone else in your family can leave with a copy of their record, in a family of their own.",
    keywords: ["move out", "graduate", "graduation", "own account", "leave", "grown up", "18", "separate family", "retention", "recovery phrase", "independence"],
    appRoute: "/people",
    related: ["managed-vs-login", "add-a-person", "close-account"],
    Body: () => (
      <>
        <p>
          Two kinds of people can leave your family with a copy of their record and start one of
          their own: a <strong>login member</strong> who already signs in here, or a{" "}
          <strong>managed person</strong> who never has. Both end the same way — a brand-new
          family of their own, seeded with their history — but they start from different places.
        </p>
        <h2>A login member moving out</h2>
        <p>
          Only the person with that login can start their departure. From Settings → Families,
          they can leave and choose what stays, taking a copy if they want one. They can also open
          their own <HelpLink to="/people">page</HelpLink> and use <strong>"Move to a separate family"</strong>.
          An owner or admin cannot move out or delete another person's login-owned record.
        </p>
        <h2>Handing a managed person their record</h2>
        <p>
          A managed person — someone who has never signed in, like a child turning 18 — can't do
          this themselves. Instead, an owner or admin opens their page and uses{" "}
          <strong>"Hand their record over"</strong>. That makes a link for you to copy and send them.
          The link holds the key to their record, so no email from us contains it. If they say it's incomplete
          or has expired, use Resend on the Users page to make a new one. A link can't move a journal or
          anything else kept private, so none is made while there is any. Give them a login instead, and they
          can leave with everything.
          Nothing changes until they accept: on the invite page they set a password and give the same
          three confirmations as any new account (that they're 18 or older, the terms, and consent to
          their health data being processed). Their login is created and their record moves into a new
          family after they confirm the code sent to the invited email address and finish setting up their account. If
          their recorded date or year of birth shows they're under 18, the link can't be created
          until they are.
        </p>
        <h2>Choose what stays behind</h2>
        <p>Either way, you pick what this family keeps once they've left:</p>
        <ul>
          <li>
            <strong>Full copy</strong> — nothing is removed; this family keeps everything too,
            except their private journal, which stays theirs: this family can't open it afterwards.
          </li>
          <li>
            <strong>Basic profile only</strong> — this family keeps their name, photo and
            relationships; their medical data moves with them.
          </li>
          <li>
            <strong>Basic profile + hereditary conditions</strong> — the same, but conditions
            flagged hereditary stay too, so family history keeps working for everyone left behind.
          </li>
        </ul>
        <Callout kind="note">
          <p>
            Choosing anything other than "Full copy" removes that data from this family for
            good — review it carefully before confirming.
          </p>
        </Callout>
        <h2>The recovery phrase, shown once</h2>
        <p>
          Every new family gets a one-time recovery phrase. When someone moves themselves out, it
          is shown only to them, once in the dialog. A "hand their record over" invite shows it only to the person
          accepting — never to whoever sent the invite — after they confirm the code sent to the invited email address and finish setting up their account.
          Either way, write it down immediately; it is never shown again.
        </p>
        <h2>Staying connected</h2>
        <p>
          {/* ↔ Android HelpContent.kt / iOS HelpContent.swift: own-account-move-out. */}
          Both flows offer <strong>"Send a connection request"</strong> (on by default).
          The other family must accept the request and confirm the person before sharing starts.
          A suggestion does not confirm anyone. Review pending requests and person links on{" "}
          <HelpLink to="/help/connect-families">Connections</HelpLink>.
        </p>
        <ActionRow>
          <HelpLink to="/people">Open People and tree</HelpLink>
        </ActionRow>
      </>
    ),
  },
];
