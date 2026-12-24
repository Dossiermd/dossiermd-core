---
title: "ADR-0086: The server has no LibreView connection"
sidebar_label: "0086: No LibreView on the server"
sidebar_position: 86
sidebar_custom_props:
  area: "Health data"
description: Why the server's own LibreView glucose pull was removed, leaving the phone apps and CSV import.
---

# ADR-0086: The server has no LibreView connection

- **Status:** Accepted
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

[ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone) moved the LibreView pull to the phone, so
that a person's LibreView password never reaches the server. It left the older server-side pull in
place for API use, behind a setting that was off by default (`DM_LIBREVIEW_ENABLED`). No app
offered it.

That pull has to open the stored password in the background, with nobody signed in. Families now
hold their keys on their own devices, so the server refused the connection for every new family.
What was left was an endpoint that could not succeed, and code that a security review still had to
read.

## Options considered

### Make it work again

The server would keep each person's LibreView password in a form it can open by itself. That
brings back both problems ADR-0027 names: one place that holds reusable passwords for medical
accounts, and one server address for every person's sign-in.

### Leave it off

No work, but the endpoint, its setting and its tests stay, and none of them does anything.

### Remove it (chosen)

The phone apps and CSV import cover what people use.

## Decision

The server has no LibreView connection. The connect endpoint, `DM_LIBREVIEW_ENABLED` and the
server's LibreLinkUp client are gone. A value left in `.env` is ignored.

- The Android and iOS apps pull LibreView on the phone, as ADR-0027 describes.
- LibreView history still comes in as a CSV file.
- The operator console can still turn the LibreView card off for the phone apps.

## Consequences

- The server never asks for a LibreView password and never calls LibreView.
- The LibreLinkUp protocol code exists twice, on Android and iOS, instead of three times.
- Only a family whose keys the server held could ever connect, so no family that holds its own
  keys has a stored LibreView password. An older installation's connection no longer syncs.
  Deleting it through the API removes the stored password.
- Live glucose from LibreView still needs a phone app.

## Where it lives

- [`android/app/src/main/java/com/dossiermd/data/LibreLinkUpClient.kt`](gh:android/app/src/main/java/com/dossiermd/data/LibreLinkUpClient.kt)
  and [`ios/DossierMD/Data/LibreLinkUpClient.swift`](gh:ios/DossierMD/Data/LibreLinkUpClient.swift): the pull
- [`tests/test_libreview_client_policy.py`](gh:tests/test_libreview_client_policy.py): no server
  endpoint, and no app that sends the password
