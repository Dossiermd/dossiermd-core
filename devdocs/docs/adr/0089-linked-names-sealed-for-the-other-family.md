---
title: "ADR-0089: A linked person's name is sealed for the other family"
sidebar_label: "0089: Names on person links"
sidebar_position: 87
sidebar_custom_props:
  area: "Encryption and privacy"
description: How two families that hold their own keys see who a person link is about.
---

# ADR-0089: A linked person's name is sealed for the other family

- **Status:** Accepted
- **Date:** 2026-12-27
- **Deciders:** Project maintainers

## Context

Two connected families can link a person: "the brother I track" is "the account holder in his own
family". A confirmed link joins the two trees and lets hereditary conditions be shared, so
confirming the wrong person sends health data to the wrong family.

[ADR-0059](/adr/0059-tno-zero-standing-key) moved families' keys onto their members' devices, and
people's names are sealed under those keys. One family's request can't open the other's names. The
link screens listed the other family's people without names, and proposing a link failed.

## Options considered

### Show the link without a name

It needs no new data. But people would confirm a link without knowing who it is about.

### Share the other family's list of people

The proposer could then pick both people. Every name in a family would cross to the other as soon
as the two connect, before anyone asks for a link.

### Seal the one name on the link (chosen)

The name of the person being linked crosses, and nothing else is copied.

## Decision

When a family offers a person, the server seals that person's name to the other family's public
vault key and stores it on the link. When the other family confirms, its person's name is sealed
back the same way. The request that offers or confirms a person already carries the key that opens
the name, so the server sees nothing it could not see before.

- The name is written once. A later rename does not change what someone confirmed.
- The associated data names the link and the column, so a sealed name can't be moved to another
  link.
- The proposer offers only its own person. The other family says who that is. No route
  lists another family's people to choose from.
- The server refuses to confirm a link whose offered name can't be read.
- A name that can't be read is sent as null, and the apps say "Relative from" and the family's name.
- Removing the link, disconnecting or erasing the person deletes the sealed name.

## Consequences

- Both families see who a link is about before and after they confirm it.
- The combined tree shows names for your own people, including the people you linked. Other
  relatives in a family that holds its own keys have no name there.
- Each sealed name uses one of the unread one-way writes a family accepts from others. When that
  allowance is used up, an offer is refused until the other family opens the app. Offers have a
  daily limit per family.
- A misspelt name stays on the link until someone removes it and offers the person again.

## Where it lives

- [`app/services/link_names.py`](gh:app/services/link_names.py): sealing, opening and deleting the
  name
- [`app/api/links.py`](gh:app/api/links.py): the link routes
- [`tests/test_link_names.py`](gh:tests/test_link_names.py): two families that hold their own keys
