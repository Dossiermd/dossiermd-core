---
title: "Set up the Home Assistant integration"
sidebar_label: "Home Assistant"
sidebar_position: 7
description: "Install the DossierMD custom integration in Home Assistant, connect it with a personal access token, and forward readings from a smart scale or cuff into a person's record."
---

# Set up the Home Assistant integration

The DossierMD integration brings one family into Home Assistant: the latest readings as sensors,
appointments as a calendar, and today's doses as a to-do list. With a write token it also sends
readings from devices Home Assistant already reads, such as a smart scale, into a person's record.
This guide installs it and connects it.

It is a plain client of the public API, with no other access to DossierMD. Its code is in
[`integrations/home-assistant/`](gh:integrations/home-assistant/).

## Before you start

- Home Assistant 2024.12 or later, with access to its `config` directory.
- A DossierMD server that answers on `/api/v1`. Check it with
  [Find your API address](find-your-api-address.md).
- Home Assistant must be able to reach that address.

## Create a token

1. In the DossierMD web app, open **Settings**, then the **Advanced** section.
2. On the **Developer** card, select **Open developer settings**, then **Create API key**.
3. In **Name**, type `Home Assistant`.
4. Under **Access**, choose one:
   - **Read only**, to show data in Home Assistant.
   - **Read & write**, to also log readings, doses and events from Home Assistant.
5. Open **Advanced options** and choose when the key **Expires**.

   When the key expires, Home Assistant asks for a new one. Choose **Never** only if you will
   revoke the key yourself when you stop using it.

6. Type your password in **Current password**, and a code if your account has two-factor sign-in.
7. Select **Create key**, and copy the key.

If you pick **Custom…** instead, include `profile:read`. The integration lists the family's people
with it, and refuses a key without it. Every other scope is optional; the integration leaves out
the entities a key cannot serve.

## Install the integration

1. Copy the [`custom_components/dossiermd/`](gh:integrations/home-assistant/custom_components/dossiermd/)
   directory into Home Assistant's `config/custom_components/` directory.
2. Restart Home Assistant.
3. Go to **Settings**, **Devices & services**, **Add integration**, and choose **DossierMD**.
4. In **Server URL**, type the address where you sign in to DossierMD, for example
   `https://dossiermd.example.com`. Leave out `/api/v1`; the integration adds it.
5. In **Personal access token**, paste the key.
6. Submit the form.

   Home Assistant adds one device for each person in the family. Each device has a sensor for
   each series with a recent reading, plus the calendar, the to-do list and the dose and
   appointment sensors the key allows.

If you see **That token was rejected**, the key was not copied in full or has been revoked.
If you see **Could not reach that server**, check the address with
[Find your API address](find-your-api-address.md).

## Change how often it updates

1. Go to **Settings**, **Devices & services**, **DossierMD**, **Configure**.
2. Set **Update interval (minutes)**. The default is 10.

   One refresh costs about five requests. A token has 60 requests a minute by default, so keep the
   interval at a few minutes.

3. Set **Calendar lookahead (days)**, how far ahead the appointment sensors look. The default is
   60.
4. Set **Show readings logged within (days)**. A series with nothing newer stops appearing as a
   sensor. The default is 365.

## Forward a device's readings into DossierMD

This needs a **Read & write** key.

1. Copy the [`blueprints/automation/dossiermd/`](gh:integrations/home-assistant/blueprints/automation/dossiermd/)
   directory into Home Assistant's `config/blueprints/automation/` directory.
2. In Home Assistant, go to **Settings**, **Automations & scenes**, **Blueprints**, and create an
   automation from **Mirror a Home Assistant sensor into DossierMD**.
3. Choose the **Source sensor**, the **Person** and the **Metric**.
4. Save the automation.
5. Take a reading with the device.

   The reading appears in the person's record in DossierMD, marked as coming from a device
   through Home Assistant.

The integration sends an `Idempotency-Key` made from the reading itself, so the server ignores a
repeat of the same reading for 24 hours. A restart or a sensor that reports the same value twice
does not log it twice.

You can also call the `dossiermd.log_measurement`, `dossiermd.log_dose` and
`dossiermd.create_event` actions from your own automations. The integration's
[README](gh:integrations/home-assistant/README.md) has examples.

## What stays out of Home Assistant

- Records and medications marked **Keep private** in DossierMD, and calendar entries linked to
  them, never reach Home Assistant. The public API filters them out on the server.
- Home Assistant's recorder keeps a history of every sensor value. To keep health readings out
  of it, exclude the DossierMD entities in your `recorder:` configuration.
- Revoking the key in DossierMD cuts Home Assistant off at its next refresh.

## Related

- [Work within rate limits](stay-within-rate-limits.mdx)
- [The public API and MCP servers](../../explanation/architecture/public-api-and-mcp.md#example-client-home-assistant)
