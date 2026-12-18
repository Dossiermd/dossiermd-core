# Contributing to DossierMD

Thank you for helping. This page is the short version; the full contributor guides live in the
documentation site under [`devdocs/docs/how-to/contributing/`](devdocs/docs/how-to/contributing/).

## Before you start

- **Security problems are not issues.** Report a vulnerability privately through
  [Report a vulnerability](https://github.com/Dossiermd/dossiermd-core/security/advisories/new).
  [`SECURITY.md`](SECURITY.md) explains the threat model.
- **Bugs and ideas** go in an issue, using the bug report or feature request form. For a large
  change, open the issue first so the approach can be agreed before you write the code.
- **Read the design principles**
  ([design-principles.md](devdocs/docs/explanation/design/design-principles.md)). Two bind every
  change: the same product serves a non-technical patient, a self-hoster and a homelab
  enthusiast, and backup and export keep working end to end.

## Licence and the CLA

DossierMD is source-available under the [PolyForm Shield License 1.0.0](LICENSE). Every pull
request needs a signed [Contributor License Agreement](CLA.md). You sign once, by posting the
comment the CLA check asks for on your first pull request.

## Making a change

1. Set up the parts you will change:
   [Set up a development environment](devdocs/docs/how-to/contributing/set-up-a-dev-environment.md).
   New here? [Make your first contribution](devdocs/docs/tutorials/first-contribution.md) walks
   through one small change from start to finish.
2. Work on a branch of your fork. Keep a pull request to one change.
3. Keep the clients in step. A patient feature ships on web, Android and iOS in the same pull
   request, or the gap gets an issue:
   [Ship a feature on every client](devdocs/docs/how-to/contributing/ship-a-feature-on-every-client.md)
   and [Change shared client logic](devdocs/docs/how-to/contributing/change-shared-client-logic.md).
4. A fix comes with a test that fails without it.
5. Run the checks for what you touched:
   [Run the tests](devdocs/docs/how-to/contributing/run-the-tests.md). Changes to the API, the
   database or the offline viewer have their own steps:
   [Change an API endpoint or model](devdocs/docs/how-to/contributing/change-the-api.md),
   [Write a database migration](devdocs/docs/how-to/contributing/write-a-migration.md) and
   [Rebuild the offline viewer](devdocs/docs/how-to/contributing/rebuild-the-offline-viewer.md).
6. When a change alters something the documentation describes, update that page in the same pull
   request: [Write documentation](devdocs/docs/how-to/contributing/write-docs.md).

## Pull requests

- Open the pull request as a **draft**. CI does not run on drafts. Mark it ready for review when
  the work is done; that starts the checks.
- Describe what changed and why, and link the issue it addresses.
- One check must pass before a merge: **CI passed**, which waits for every lane that applies to
  your change. The CLA check must pass too.
- Pin any new GitHub Action or container image by its full commit SHA or digest, never by a tag.
