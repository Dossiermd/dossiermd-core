---
title: "Open a protected archive"
sidebar_label: "Open a protected archive"
sidebar_position: 5.5
description: "Turn a passphrase-protected .enc archive back into a ZIP on your computer, with no server and no internet."
---

# Open a protected archive

This guide turns an archive that was downloaded with a passphrase (a file that ends in `.enc`)
back into the ZIP it was made from. It uses the unlock page: one HTML file that works from your
disk. You need no DossierMD server, no account and no internet connection.

You need:

- the `.enc` file;
- the archive passphrase, which is the one typed when the archive was downloaded and not the
  family's recovery phrase;
- a computer with a current version of Chrome, Edge or Firefox.

## Get the unlock page

1. In the web, Android or iOS app, open **Your data**.

2. Select **Save the unlock page**. In the phone apps, open **Opening a protected archive** first.

3. Keep `dossiermd-unlock.html` in the same place as the `.enc` file.

   The page holds no personal data and no passphrase. One copy opens every protected archive.

If you have no DossierMD to save it from, download
[`dossiermd-unlock.html`](gh:shared/dossiermd-unlock.html) from the source code.

## Open the archive

:::warning[The ZIP is not protected]
Anyone who has the unlocked ZIP can read the health records in it. Save it only on a computer you
trust, and delete it when you no longer need it.
:::

1. Open `dossiermd-unlock.html` in the browser.

2. Choose the `.enc` file.

3. Type the archive passphrase and select **Unlock**.

   The check takes a few seconds. The page then shows **Save the ZIP**.

4. Select **Save the ZIP**.

5. Unzip the file and open `index.html` in the unzipped folder.

   The record opens offline.

## If it does not open

| Message | Cause | What to do |
| --- | --- | --- |
| "That passphrase does not open this file." | The passphrase is wrong, or the start of the file is damaged. | Check capital letters and the keyboard layout. Then try another copy of the file. |
| "This file is damaged or incomplete." | The passphrase is right, but part of the file is missing or changed. | Copy or download the file again. |
| "This is not a protected DossierMD archive." | The file is something else, such as a ZIP that has no passphrase. | Choose the file that ends in `.enc`. |

The page saves nothing after any of these messages. Nobody can recover a forgotten passphrase.

The page reads the format that
[Passphrase-wrapped archive](../../reference/file-formats.md#passphrase-wrapped-archive)
describes. Its source is in [`viewer/unlock/`](gh:viewer/unlock/).
