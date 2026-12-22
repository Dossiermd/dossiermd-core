---
slug: /release-notes
title: "Release notes"
sidebar_label: "About release notes"
sidebar_position: 0
description: "How DossierMD releases are numbered, what the release notes cover, and how to use them before an upgrade."
---

# Release notes

These pages say what changed in each DossierMD release, and what you must do when you upgrade a
self-hosted installation to it. They are for self-hosters. Read them together with [Upgrade to a
new release](../how-to/self-hosting/upgrade.md), which has the procedure.

## Releases

| Release | Date | Upgrade needs action? |
| --- | --- | --- |
| [v0.2.0](v0-2-0.md) | 21 December 2026 | Yes: a new installation; there is no upgrade from v0.1.x |

### Earlier releases

The `v0.1.x` releases came from the repository the project worked in before. They are not in
this repository's history, and there is no upgrade path from them to v0.2.0.

- v0.1.4, 12 November 2026: server-side sessions, the master key held by the key service, and
  operator passkeys.
- v0.1.3, 14 October 2026: fixes.
- v0.1.2, 13 October 2026: new required settings and host ports.
- v0.1.1, 31 July 2026: a choice of how the master key is held in production.
- v0.1.0, 19 July 2026: the first tagged release.

## How releases are numbered

A release is a git tag on `main` named `vMAJOR.MINOR.PATCH`, with a GitHub release of the same
name. v0.2.0 is the first release from the public repository.

DossierMD is before version 1.0, and the project does not promise semantic versioning. Any
release can add a required setting, change a default or need a step from you. Read the page for
every release between yours and the one you move to.

## What the notes cover

Each page covers what you build from the tag: the API, the worker, the key service, the AI
service, the web app and the operator console. The Android and iOS apps are not covered here.

Each page starts with what you must do, because that is what breaks an upgrade. Then it lists
the changes you and the people who use your installation will notice. A page is a summary, not a
list of every change.

The settings named on these pages are described in [Configuration
settings](../reference/configuration.md), and the commands in [Operator command
line](../reference/cli.md). Those two pages describe the current code, which can be newer than a
given release.

## Skipping releases

You can move across several releases in one upgrade. `python -m app.cli migrate` applies every
migration in between, in order. You still need the steps of every release you skip, oldest
first. Where a later release replaces an earlier step, the later page says so.

In production, most missing settings show up when the API starts: it refuses to run and lists
each problem under `Insecure production configuration:`. [Troubleshooting](../how-to/self-hosting/troubleshooting.md#insecure-production-configuration)
explains the common messages.

## Going back

There is no supported downgrade. Several migrations change data in a way that their downgrade
does not undo. To go back to an earlier release, restore the database dump you took before the
upgrade, as [Upgrade to a new release](../how-to/self-hosting/upgrade.md#if-the-upgrade-fails)
describes.
