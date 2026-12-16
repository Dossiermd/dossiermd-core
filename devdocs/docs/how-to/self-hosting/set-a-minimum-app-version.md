---
title: "Set a minimum app version"
sidebar_label: "Minimum app version"
sidebar_position: 12.5
description: "Stop app versions that are too old for your server, show their users an Update required screen, and keep the 90-day support window for the phone apps."
---

# Set a minimum app version

This guide sets the lowest version of the web, Android and iOS apps that your server serves. An
older app then shows an "Update required" screen and makes no further use of the API.
[ADR-0062](/adr/0062-client-version-signal-and-minimum-version) records the design.

Use a minimum when a release changes something an older app cannot handle. You do not need one
for ordinary upgrades.

## What an old app does

- Every request from the apps states the app's kind and version. The API answers a version
  below your minimum with HTTP 426 and the code `client_upgrade_required`.
- The web app asks the person to reload the page. The phone apps link to their store.
- The person stays signed in. Data saved on the device and entries waiting to be sent are kept,
  and are sent after the update.
- Requests that state no version are not refused: API keys, the Home Assistant plugin and
  scripts keep working. The minimum is not an access control.

## Choose the values

- **Web.** The web app is served with your server, so a reload gets the current build. You can
  set the minimum to the version you are deploying.
- **Android and iOS.** People update phone apps late. The project supports every phone app
  version released in the last 90 days. Set a phone minimum no higher than the oldest version
  released within the last 90 days.

To find that version, list the release tags with their dates:

```bash
git tag --list 'v*' --sort=-creatordate --format='%(creatordate:short) %(refname:short)'
```

Take the oldest tag whose date is within the last 90 days. That tag, or any older one, is a safe
phone minimum.

## Set the minimum

1. Open `.env`.
2. Set the values you need. Leave a value empty for no minimum.

   ```bash
   DM_MIN_CLIENT_VERSION_WEB=1.6.0
   DM_MIN_CLIENT_VERSION_ANDROID=1.4.0
   DM_MIN_CLIENT_VERSION_IOS=1.4.0
   ```

3. Restart the API.

   ```bash
   docker compose up -d api
   ```

   The API refuses to start if a value is not a version.

4. Read the public policy.

   ```bash
   curl -s https://app.example.com/api/client-policy
   ```

   You should see the values you set:

   ```json
   {"minimum_versions":{"web":"1.6.0","android":"1.4.0","ios":"1.4.0"}}
   ```

5. Check a refusal by stating an older version.

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' \
     -H 'X-Client: android' -H 'X-Client-Version: 1.0.0' \
     https://app.example.com/api/instance-info
   ```

   You should see `426`.

## Remove a minimum

1. Set the value to empty in `.env`.
2. Restart the API.

Apps showing "Update required" return to normal when the person chooses **Check again**, or the
next time the app starts.

## Related pages

- [Configuration reference](../../reference/configuration.md)
- [Upgrade DossierMD](upgrade.md)
