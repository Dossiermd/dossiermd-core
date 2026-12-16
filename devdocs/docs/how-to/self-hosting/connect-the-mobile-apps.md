---
title: "Connect the mobile apps to your server"
sidebar_label: "Connect the mobile apps"
sidebar_position: 1.7
description: "Point the Android and iOS apps at your own DossierMD server from their sign-in screen."
---

# Connect the mobile apps to your server

This guide connects the Android and iOS apps to your own DossierMD server. You type your
server's address on the app's sign-in screen. You do not need to build the app yourself.

The web app works on phones in the browser and needs nothing extra.

## Before you start

You need:

- an installation that serves the API over HTTPS at `/api/` on the same address as the web app,
  as in [Install DossierMD on a server](install-on-a-server.md) and [Serve DossierMD over
  HTTPS](serve-over-https.md). The apps accept only `https` addresses, and only a server at the
  root of its address (`https://health.example.com`, not `https://example.com/dossiermd`).
- a certificate from a public authority, such as Let's Encrypt. The apps trust only the phone's
  built-in certificate authorities, so a self-signed certificate does not work.
- an account created in the web app. The mobile apps offer sign-in only.

## Connect the app

1. Open DossierMD on the phone.

2. On the sign-in screen, find **Region** under the sign-in form.

3. Choose **Your own server**.

   On Android it is a chip beside the two regions. On iOS it is in the **Region** menu.

4. Type your server's address, for example `health.example.com`.

   You can leave out `https://`. The app adds it. A port is allowed, for example
   `health.example.com:8443`. The app adds `/api/` itself.

5. Tap **Connect**.

   The app reads your server's public `/api/client-policy` before it changes anything. It sends
   no account details for this check and does not follow a redirect.

6. Check the address under **Region**.

   The sign-in screen now says **Signing in to health.example.com**.

7. Sign in with the account you made in the web app.

8. If the app shows your server's security key fingerprint, compare it with the one the person
   who runs the server gives you, then tap to trust it.

   The app asks once for each server. It stores the key and refuses a different key later.

:::warning[Connect only to a server you trust]
Whoever runs the server holds your health records. The app shows the server's address on the
sign-in screen so that you can check it before you sign in. A link or message that asks you to
change the server is a reason to stop and check.
:::

## Switch servers

You can change the server only while you are signed out. When you change it, the app removes the
saved sign-in, the offline copy of your records and any entries still waiting to upload. They
belong to the old server, and the app never sends them to a different one. Let any waiting
entries upload before you sign out.

## If the app cannot connect

If you see **Couldn't reach a DossierMD server at …**, check these things in order:

1. Open `https://health.example.com/api/client-policy` in the phone's browser. You should see a
   short JSON answer that starts with `{"minimum_versions":`.
2. If you see the web app's page instead, your reverse proxy does not send `/api/` to the API.
   See [Find your API address](../integrating/find-your-api-address.md).
3. If the browser warns about the certificate, replace it with one from a public authority.

If the app says **Your server must use https.**, the address starts with `http://`. Serve the
installation over HTTPS first.

## What does not work yet

- **Passkeys.** The apps' passkeys are tied to the hosted service's domains. On your own server,
  sign in with your password and, if you set one up, your authenticator app.
- **Creating an account in the app.** Create it in the web app.
- **Invitation and sign-in links** that open in the app go to the hosted service only. Open them
  in the browser.

With `DM_TNO_MODE=enforce`, which production requires, accounts sign in without sending the
password to the server. The apps can sign in to such an account, but they cannot create one,
change its password or sign-in email, manage its second factors, or complete an action that asks
for the password again; they send the person to the web app. See [Authentication, sessions and
account recovery](../../explanation/security/authentication-and-sessions.md).

## For developers

A debug build of the Android app also offers a `DEV` environment, whose address you set with
`mm.apiBaseUrl` in `android/local.properties`, and a debug build of the iOS app offers **Dev**,
which is `http://localhost:7400/` for the iOS Simulator. Release builds offer neither. The server
choice lives in [`Environments.kt`](gh:android/app/src/main/java/com/dossiermd/data/Environments.kt)
and [`Environments.swift`](gh:ios/DossierMD/Data/Environments.swift), and the address rules in
[`ServerAddress.kt`](gh:android/app/src/main/java/com/dossiermd/data/ServerAddress.kt) and
[`ServerAddress.swift`](gh:ios/DossierMD/Data/ServerAddress.swift).

## What the server needs for the apps

The apps sign in with tokens, not browser cookies, so the browser origin settings do not apply to
them. Everything else is as for the web app: the same HTTPS address, the same `/api` path and the
same sign-in rules. The live-update stream and uploads go through the same proxy; see [Serve
DossierMD over HTTPS](serve-over-https.md#streamed-responses).
