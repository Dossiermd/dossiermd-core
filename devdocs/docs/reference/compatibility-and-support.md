---
title: "Compatibility and support"
sidebar_label: "Compatibility and support"
sidebar_position: 8.6
description: "Which server releases we support, which app versions work with a server, how the apps learn what a server offers, where to get help and which releases receive security fixes."
---

# Compatibility and support

This page states which DossierMD releases we support, how the web, Android and iOS apps stay
compatible with a server that is older or newer than they are, and where to get help. It is for
self-hosters and for people deciding whether to run DossierMD.

## Releases

A release is a `vX.Y.Z` tag on the repository. The server images and the apps are built from the
same tags. A minor release (`Y`) adds features and can change the database schema. A patch
release (`Z`) fixes faults in a minor release.

## Supported server releases

| Release | Supported |
| --- | --- |
| The current minor release | Yes |
| The two minor releases before it | Yes |
| Older minor releases | No |

When `1.6` is the current minor release, `1.6`, `1.5` and `1.4` are supported, each at its newest
patch release. "Supported" means that we answer questions about it and accept bug reports
against it. Fixes are made on the newest release; the fix for a supported older release is to
[upgrade](../how-to/self-hosting/upgrade.md).

## Security fixes

Security fixes go to the **latest release only**. We do not backport them to older minor
releases. To receive a security fix, upgrade to the latest release.

Report a vulnerability privately, never in a public issue: see
[Report a security vulnerability](../how-to/security/report-a-vulnerability.md).

## App versions and the server

Phone apps from the app stores stay installed for months, so an app often meets a server that is
older or newer than it is.

- **Minimum app version.** The operator can set a minimum version for each app with
  `DM_MIN_CLIENT_VERSION_WEB`, `DM_MIN_CLIENT_VERSION_ANDROID` and `DM_MIN_CLIENT_VERSION_IOS`.
  The public `GET /client-policy` returns these minimums, and the API refuses an older app with
  HTTP 426 `client_upgrade_required`. The app then shows "Update required". See
  [ADR-0062](/adr/0062-client-version-signal-and-minimum-version) and
  [Set a minimum app version](../how-to/self-hosting/set-a-minimum-app-version.md).
- **Phone app window.** Any phone app version released in the last 90 days keeps working. An
  operator keeps this window by never setting a phone minimum above the oldest version released
  within it.
- **Features the server does not have.** After sign-in, each app shows a feature only when the
  server's resolved feature-flag map reports it on. A flag that the server does not send is off,
  so a newer app hides a feature an older server does not know about.

## Optional features a server may not offer

Some features depend on the server's setup. The apps read each of these after sign-in and hide
what the server reports off, so a self-hosted server shows no dead controls.

| Feature | What the apps read | On a community server |
| --- | --- | --- |
| Support tickets, in-app feedback and help-article votes | The `support` and `feedback` feature flags | Absent: these belong to the hosted service's extension, and without it the routes and flags do not exist |
| Email for invitations | `email_configured` on `GET /me` | Off until you configure SMTP; the apps then say that no email is sent and offer the link to copy |
| Importing a portable archive | `archive_import_enabled` on the family's usage read | Off unless `DM_ARCHIVE_IMPORT_ENABLED` is set |

## Getting help

Help is community support through [GitHub issues](https://github.com/Dossiermd/dossiermd-core/issues).
It is best effort, with no response time. Before you open an issue, read
[Troubleshooting](../how-to/self-hosting/troubleshooting.md) and
[Known limitations](known-limitations.md). In the issue, give your release tag, how you installed
DossierMD and what you saw. Do not paste health data, secrets or keys.
