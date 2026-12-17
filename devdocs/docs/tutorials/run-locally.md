---
title: "Run DossierMD on your computer"
sidebar_label: "Run DossierMD locally"
sidebar_position: 1
description: "Start the full DossierMD stack on your own computer with Docker, create the first account and save its recovery phrase."
# MDX, for the numbered callouts on the screenshots (src/components/annotated/).
mdx:
  format: mdx
---

import Annotated from "@site/src/components/annotated";
import signUpForm from "@site/static/img/screenshots/sign-up-form.png";
import recoveryPhrase from "@site/static/img/screenshots/recovery-phrase.png";
import homeAfterSignUp from "@site/static/img/screenshots/home-after-sign-up.png";
import recordDialog from "@site/static/img/screenshots/record-a-measurement-dialog.png";
import weightOnChart from "@site/static/img/screenshots/weight-reading-on-chart.png";

# Run DossierMD on your computer

In this tutorial you start the whole DossierMD stack on your own computer, create the first
account and save its recovery phrase. It takes about half an hour, most of it waiting for the
first build. You need no experience with Python or Node: Docker runs everything.

When you finish, you will have a DossierMD at `http://localhost:7401` on your own computer. It is
a place to try things. To run DossierMD for your family on a server,
follow [Install DossierMD on a server](../how-to/self-hosting/install-on-a-server.md) after this.

## What you need

- Docker with Docker Compose 2.20 or later. Docker Desktop on macOS or Windows works, and so
  does Docker Engine on Linux. Check the Compose version with `docker compose version`.
- Git.
- Python 3, only to generate random secrets.
- Several gigabytes of free disk space. The AI service image includes speech and embedding
  models.

## Get the code

1. Clone the repository and go into it:

   ```bash
   git clone https://github.com/Dossiermd/dossiermd-core.git dossiermd
   cd dossiermd
   ```

2. Copy the example settings file to `.env`. (The [Config lab](../playground/config-lab.mdx) can write this file for you, secrets included; this tutorial does it by hand.)

   Run:

   ```bash
   cp .env.example .env
   ```

   `.env` is where DossierMD reads its settings. It holds secrets, so never commit it or share it.

## Make the secrets

DossierMD needs its secrets before it starts. The **master key** is the root secret of the installation: the keys behind sign-in and the
secrets the server stores for itself derive from it or are wrapped by it. The **JWT secret**
signs sign-in tokens.

:::danger[The master key cannot be replaced]
`.env.example` sets `DM_TNO_MODE=enforce`, so the family you create in this tutorial is a
[zero-standing-key family](../explanation/security/encryption-model.md#zero-standing-key-families):
its data keys are made in your browser, and the master key does not open them. The sign-in keys
of every account do derive from the master key, so if you lose it nobody can sign in, and only a
family's encrypted backup and recovery phrase bring its data back. For this tutorial that only
costs you test data. On a real installation, keep a copy of the key somewhere safe and separate
from the server.
:::

1. Generate the master key:

   ```bash
   python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"
   ```

   You see one line of about 44 characters that ends in `=`.

2. Open `.env` in a text editor. Find the line `DM_MASTER_KEY=` and paste the key after the
   `=`, with no spaces.

3. Generate the JWT secret:

   ```bash
   python3 -c "import secrets;print(secrets.token_urlsafe(48))"
   ```

4. In `.env`, find the line `DM_JWT_SECRET=` and paste the value after the `=`. The API and the
   worker refuse to start without it.

5. Generate five more values with the command from step 3, one at a time, and paste them
   after `DM_KMS_SERVICE_TOKEN=`, `DM_KMS_WORKER_TOKEN=`, `DM_KMS_PROBE_TOKEN=`,
   `DM_AI_SERVICE_TOKEN=` and `DM_POSTGRES_PASSWORD=`. The first three are the credentials of
   the API, the worker and the API's readiness probe for the key service; the fourth is the
   credential the API and the worker present to the AI service; the last is the database
   password. Each one must be different. Docker Compose refuses to start without them.

6. Save `.env`.

## Start the stack

:::note[Only this computer can reach the stack]
Docker Compose publishes ports 7400 to 7402 on `127.0.0.1`, so only this computer can open them.
[Keep your installation private](../how-to/self-hosting/keep-your-installation-private.md)
explains how to reach DossierMD from other devices.
:::

1. Build and start every service:

   ```bash
   docker compose up --build
   ```

   The first build downloads base images and installs dependencies. It can take 15 minutes or
   more. The terminal then fills with log lines from each service. Leave it running.

2. Open a second terminal in the same folder.

3. Check the services:

   ```bash
   docker compose ps
   ```

   Wait until the `api` row shows `(healthy)`. On the first start the API creates the database
   tables, so this can take a few minutes. The `worker` starts once the API is healthy.

You now have these services running on your computer:

| Address | What it is |
| --- | --- |
| `http://localhost:7401` | The web app, for patients and families |
| `http://localhost:7402` | The operator console, a separate app with its own login |
| `http://localhost:7400` | The API that both apps call |

The `edge` service builds both apps and serves them, the same way a server install does. To
work on the web app or the console with live reload, start the Vite dev servers instead:
stop the edge with `docker compose stop edge`, then run `docker compose --profile dev up web admin`.

The database, Redis, the key service and the AI service have no published port. Only the API and
the worker can reach them. [Services, ports and networks](../reference/services-and-ports.md)
lists every service.

## Create the first account

1. Open `http://localhost:7401/register` in your browser.

2. Fill in the form: your name, a name for your family's space, your country, your email address
   and a password.

   The email address does not need to be real, because no email leaves your computer in this
   setup.

   <Annotated
     src={signUpForm}
     alt="The Create your space form filled in with the name Alex Example, the space name The Examples, the country United Kingdom, the email alex@example.com and a hidden password, with the three confirmations ticked above the Create account button."
     width={1280}
     height={2464}
     maxWidth={520}
     callouts={[
       { x: 17.6, y: 65.5, box: [21.2, 63.9, 57.4, 12.6], text: <>The three confirmations. You tick them in step 3.</> },
       { x: 17.6, y: 85.8, box: [21.2, 83.8, 57.6, 4.2], text: <><strong>Create account</strong>, which you select after them.</> },
     ]}
   />

   :::warning[The page may say "Could not create your account."]
   On the current code, the page can show this message after the next step although the server
   accepted the sign-up. If it does, run `docker compose logs api | grep "verify-email"` in the
   second terminal and open the newest link it prints. Select **Confirm**, type your password
   when the page asks, and select **Confirm** again. You then see **One last thing**: continue
   at [Save the recovery phrase](#save-the-recovery-phrase).
   :::

3. Tick the three confirmations under the form, then select **Create account**.

   A **Verify server security keys** dialog opens. Your browser is about to send your family's
   encrypted keys to this server for the first time, so it shows the server's key and asks you
   to check it.

4. In the second terminal, print the server's key:

   ```bash
   curl -s http://localhost:7400/auth/vault-epoch | python3 -c "import json,sys;print(json.load(sys.stdin)['epoch']['issuer_public_key'])"
   ```

   If the line matches the one in the dialog exactly, select **Trust this server**. If it does
   not, select **Cancel** and stop.

   The page changes to **Check your email** and asks for a code.

5. In the second terminal, find the code in the API log:

   ```bash
   docker compose logs api | grep "DossierMD code"
   ```

   You see a line like `Subject: Your DossierMD code: 482913`.

   DossierMD verifies an email address before it creates an account. With the default
   `DM_EMAIL_BACKEND=console`, it prints every email to the API log instead of sending it.

6. Type the six digits into the page and select **Continue**.

   The page changes to **One last thing** and shows your **recovery phrase**: 24 numbered words.

## Save the recovery phrase

:::danger[DossierMD shows the recovery phrase once]
The recovery phrase is a second key to your family's data. It restores an encrypted backup onto
a new server, and it lets a family owner back in after forgetting the password. In this custody
mode an email reset alone cannot do that, because the email does not carry the family's keys. The server does not keep it in a form it can show you again. If you lose
it, an owner or admin of the family can make a new one in **Settings → Security** while they can
still sign in.
:::

1. Write the 24 words down in order, or select **Copy phrase** and paste them into a password
   manager.

2. Tick **I’ve saved my recovery phrase somewhere safe.**

   <Annotated
     src={recoveryPhrase}
     alt="The One last thing page: a warning box headed Save your recovery phrase, the 24 numbered words of the phrase in three columns with a Copy phrase button, the ticked confirmation, and the Continue to DossierMD button."
     width={1120}
     height={1904}
     maxWidth={520}
     callouts={[
       { x: 14.5, y: 54.6, box: [19.5, 51.7, 61.5, 24.8], text: <>The 24 words, numbered in order. Write them down in step 1.</> },
       { x: 14.5, y: 79.6, box: [20.4, 76.9, 25.6, 5.3], text: <><strong>Copy phrase</strong>, if you keep the words in a password manager instead.</> },
       { x: 14.5, y: 87.2, box: [17.4, 84.8, 64.6, 4.8], text: <>The confirmation you tick in step 2.</> },
       { x: 14.5, y: 93.0, box: [17.4, 90.3, 65.2, 5.3], text: <><strong>Continue to DossierMD</strong>, for step 3.</> },
     ]}
   />

3. Select **Continue to DossierMD**.

   A **Before you start** dialog opens.

4. Tick the confirmation that DossierMD does not provide medical advice, then select
   **I understand — continue**.

   You are now signed in to your family's space.

5. A getting-started guide opens with **Welcome to DossierMD**. Select **Get started**, then go
   through it or select **Skip step** on each of its steps. Near the end it asks **What do you want to use DossierMD for?**
   Pick any answers, or none. Nothing you choose there is permanent.

   ![The Get set up dialog asking What do you want to use DossierMD for?, with four unticked choices: Manage a condition, Track my family, Store documents and Track everyday health, and Back and Continue buttons.](/img/screenshots/getting-started-question.png)

   When the guide closes, you see the **Home** page.

   <Annotated
     src={homeAfterSignUp}
     alt="The Home page for a new account: the menu on the left, a greeting to Alex with the note Not enough logged to check yet and a Log a reading button, and empty Behind you and Now and ahead sections."
     width={2560}
     height={1600}
     callouts={[
       { x: 17.4, y: 44.0, box: [1.1, 41.2, 17.8, 5.6], text: <><strong>Measurements</strong>, in the menu. You open it in the next section.</> },
     ]}
   />

## Check that it works

1. In the web app, open **Measurements**.

2. Select **Log measurement**.

   The **Record a measurement** dialog opens, with **Weight** selected.

   <Annotated
     src={recordDialog}
     alt="The Record a measurement dialog for Alex Example, with Weight selected, an empty Value field, the unit kg, optional Date, Time and Notes fields, and Cancel and Enter several readings buttons."
     width={1072}
     height={1488}
     maxWidth={520}
     callouts={[
       { x: 2.4, y: 23.8, box: [6.2, 20.4, 87.6, 6.6], text: <><strong>Measurement</strong>, already set to <strong>Weight</strong>.</> },
       { x: 2.4, y: 36.0, box: [6.2, 32.6, 43.2, 6.6], text: <><strong>Value</strong>, where you enter the weight in step 3. The unit beside it is kg.</> },
       { x: 2.4, y: 52.3, box: [6.2, 48.6, 87.6, 10.2], text: <><strong>Date</strong> and <strong>Time</strong>. You can leave them empty: a blank date means now.</> },
     ]}
   />

3. Enter a weight and select **Save**.

   The reading appears on the chart.

   <Annotated
     src={weightOnChart}
     alt="The Measurements page for Alex Example after one weight of 72.4 kg: a Weight tile, the latest reading with its date and time, and a chart with one point, a Weight (kg) axis and a Date axis."
     width={2048}
     height={2120}
     callouts={[
       { x: 79.7, y: 10.9, box: [80.3, 11.2, 17.2, 4.9], text: <><strong>Log measurement</strong>, which opened the dialog in step 2.</> },
       { x: 24.4, y: 45.2, box: [4.3, 42.9, 18.6, 6.9], text: <>The reading you saved, with the date and time it was taken.</> },
       { x: 86.6, y: 70.6, box: [89.2, 72.7, 2.6, 3.4], text: <>The same reading as a point on the chart.</> },
     ]}
   />

The reading is now in the database, encrypted with your family's data key. The next tutorial
uses it.

## Stop and start again

- To stop the stack and keep your data, press **Ctrl+C** in the first terminal, or run
  `docker compose down`.
- To start it again, run `docker compose up`. You do not need `--build` unless the code changed.

:::warning
`docker compose down -v` also deletes the Docker volumes, which hold the database. Use it only
when you want to start from nothing.
:::

## What does not work in this setup yet

:::note[Document uploads need a parser runner that Compose does not start]
DossierMD reads uploaded files in a separate, isolated parser runner, never inside the API
process. The development Compose file does not start one; the production file,
`compose.selfhost.yml`, does. Until you have one, uploading a document, importing
a health-data file or a GPS route, and voice logging fail with "Document processing is
unavailable. Please try again." Meal photos are refused as unreadable. The rest of the app works. [Uploaded files, parsing and malware
scanning](../explanation/security/files-and-scanning.md) explains why parsing is isolated.
:::

## Next steps

- [Make your first backup and restore it](first-backup-and-restore.md).
- [Create an operator account](../how-to/self-hosting/create-an-operator-account.md) to open
  the operator console at `http://localhost:7402`.
- Read [The encryption model](../explanation/security/encryption-model.md) to see what the
  master key and the recovery phrase protect.
