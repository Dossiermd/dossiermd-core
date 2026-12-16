---
title: "ADR-0063: Public core in two repositories, with the public one canonical"
sidebar_label: "0063: Public core in two repositories"
sidebar_position: 63
sidebar_custom_props:
  area: "Platform and architecture"
description: "Everything a self-hosted installation runs is developed in a public repository; code that exists only to operate the hosted service lives in a private repository that depends on the public one through explicit extension points."
---

# ADR-0063: Public core in two repositories, with the public one canonical

:::note

The licence is set by
[ADR-0065](/adr/0065-source-available-under-polyform-shield): the public code is
source-available under the PolyForm Shield License 1.0.0. The rest of this decision stands.

:::

- **Status:** Accepted (licence superseded by [ADR-0065](/adr/0065-source-available-under-polyform-shield))
- **Date:** 2026-12-08
- **Deciders:** Project owner and maintainers

## Context

DossierMD has been developed in one private repository. That repository holds the
product a self-hoster runs, and beside it the code and material that exist only because
the project also operates a hosted service: payment and plans, the support desk, the
public demo, security monitoring, the marketing site, and the deployment tooling. It
also holds internal working documents, and a history that was never written for
publication.

The project wants the product's source to be public and the product simple to run yourself. People who
trust a service with family health records should be able to read the code that
protects them, and to keep running it without the project. At the same time the hosted
service has to remain a business, and its operational detail has to stay out of public
view.

Three things make this a decision with lasting weight:

- Publication cannot be undone. A file or a commit that has been public must be treated
  as copied.
- The backend has no extension mechanism today. Every route, background job and table
  is registered in one place, and hosted features are switched off by settings, not
  absent.
- Where code is developed decides who can contribute, where the tests run, and how a
  security fix reaches users before its details are public.

## Options considered

### One public repository, with the commercial code under a different licence

The whole repository is published, and a directory of commercial code carries a
proprietary or source-available licence. Several projects with a public core work this way.

It is the simplest to operate: one tree, one pull request, no boundary to maintain
between repositories. It publishes the commercial code and the operational material,
which the project has chosen not to do, and it leaves every internal document one
mistaken commit away from being public.

### A private repository that exports a public copy at each release

Development stays in the private repository. A script copies an allow-listed part of
the tree to a public repository when a release is cut.

Cross-cutting changes stay in one pull request, and a security fix is deployed before
its code is published. The public repository becomes a series of large release
commits, which is hard to review and does not read as public development. Outside
contributions have to be imported by hand. Every test still runs in private. The
export script is itself a way for private files to leak.

### A public repository that the private one depends on

Everything a self-hosted installation runs is developed in a public repository. A
private repository holds the hosted-only code and pins the public repository at an
exact commit. The private code plugs into the public code through explicit extension
points that do nothing by default.

Private code cannot leak through a tooling mistake, because it is never in the public
working tree. The public history is the real history. Contributors use ordinary pull
requests, and the tests for the public code run in public. The costs: a change that
touches both sides takes two pull requests, a security fix needs a deliberate embargo
path, and nothing written into the public repository may describe the private side.

## Decision

We will split the project into two repositories, with the public one canonical.

- **The public repository** holds everything a self-hosted installation runs: the
  backend, the web, Android and iOS apps, the operator console, the offline archive
  viewer, the sidecars, the shared packages, their tests, the self-hosting files and
  this documentation site. All work on that code happens there.
- **The private repository** holds what exists only to operate the hosted service:
  payment and plans, the support desk, the public demo, the advanced part of attack
  detection, the marketing site, deployment tooling and internal documents. It includes the public
  repository at a pinned commit and builds the hosted images from the published public
  images.
- **The dependency runs one way.** The public code defines extension points with
  do-nothing defaults and loads an extension only when it is named in configuration,
  never by discovery. It never imports, links to or mentions the private side.
- **One test decides where a file goes:** would a self-hosted installation run it? If
  so, it is public. No patient-facing feature is private.
- **The operator console is public in a simpler form, with basic security
  monitoring.** A self-hosted installation gets the console pages it needs to run
  itself, and the monitoring one operator needs to notice and stop an attack: signal
  collection, a baseline set of detection rules, alerts sent off the host, and
  containment. Two kinds of detection stay private and are added through the same
  extension points: detection that works only while an attacker has not read it, and
  detection that only a service with many families or a staffed team needs. The hosted
  service runs with thresholds that are not published.
- **The public repository starts from a single new commit.** The earlier history is
  not published. That first snapshot is released only after automated checks for
  secrets, personal data and operational detail, and a human read. Its database
  migrations start from a new baseline that holds only the public tables.
- **The public code is source-available** under the PolyForm Shield License 1.0.0
  ([ADR-0065](/adr/0065-source-available-under-polyform-shield)). The private code is proprietary.
- **At first the public repository takes issues, not outside pull requests.** It opens
  to pull requests once a contributor agreement is in force.
- **Security fixes for exploitable faults are deployed before they are published.**
  The fix is prepared privately against the pinned public commit, deployed to the
  hosted service, then merged in public and released with an advisory. The private
  copy of a fix is short-lived by rule.
- **Self-hosters get tagged releases** cut from commits that have already run in the
  hosted service.

The main reason is that this shape removes the two failure modes we most want to
avoid. Private code cannot be published by accident, and the public code cannot
quietly fall behind a private original.

## Consequences

What becomes easier:

- Anyone can read, build and run the product, and follow its development as it
  happens.
- Outside contributions can arrive as ordinary pull requests, once the project opens
  to them.
- The tests for the public code run in public, on the hosting platform's standard
  runners.
- The hosted service is visibly the public code at a known commit, plus a private
  layer.

What becomes harder, and what we accept:

- The extension points have to be built before anything can move. Billing and the
  demo are woven into core code paths today, and erasure must keep covering the
  private tables after the split.
- An attacker can read the published detection rules. The hosted service therefore
  does not rely on the public defaults alone.
- This narrows two earlier records for self-hosted installations.
  [ADR-0053](/adr/0053-security-operations-console) offers a self-hoster the whole
  security operations layer; the first public release holds back the database decoy
  and the rules tuned on hosted traffic. The operator security agent of
  [ADR-0055](/adr/0055-mcp-servers-behind-flags) is held back too. The rest stays as
  those records describe, and stays off by default.
- A change that touches both sides lands in two steps, public first.
- The public repository needs standing guards on what people and agents write into it:
  a check before each push, a required check on each pull request, and no internal
  working documents.
- The extension points are a public interface. They are versioned, and tests in the
  public repository exercise them with a stand-in extension so that a change there
  cannot silently break the hosted service.
- The public code is not a complete description of the hosted service. The project
  says so plainly wherever it describes the service.

Follow-up work this creates: the extension points, a self-hosting kit with published
images, a server setting in the mobile apps so a store build can reach any
installation, a licence and a contributor agreement, and a publication check that
the first snapshot must pass.

We would revisit the decision if the two-step flow for cross-cutting changes proved to
cost more than expected. The fallback is the export model above, which the same
extension points and checks also support. The split is rehearsed with both
repositories private before the public one is opened, so that cost is measured while
the decision can still be reversed.

Related records: [ADR-0012](/adr/0012-progressive-disclosure-one-core) (one shared
core for every kind of user), [ADR-0014](/adr/0014-separate-operator-console-and-realm)
(the operator console), [ADR-0053](/adr/0053-security-operations-console) (security
operations) and [ADR-0057](/adr/0057-docusaurus-for-the-docs-site) (this site).
