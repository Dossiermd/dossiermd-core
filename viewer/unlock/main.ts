import { UnlockError, type UnlockFailure, unlockArchive } from "./unwrap";

const MESSAGES: Record<UnlockFailure, string> = {
  "not-protected":
    "This is not a protected DossierMD archive. Choose the file that ends in .enc. A file that ends in .zip needs no unlocking.",
  passphrase:
    "That passphrase does not open this file. Check it and try again. If you are sure it is right, this copy of the file may be damaged. Nothing was saved.",
  damaged: "This file is damaged or incomplete. Nothing was saved. Try another copy of it.",
};
const UNREADABLE =
  "The browser could not finish. The file may have moved, or it may be too large for this computer's memory. Nothing was saved.";
const UNSUPPORTED = "This browser cannot open the file. Open this page in a current version of Chrome, Edge or Firefox on a computer.";

const element = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const form = element<HTMLFormElement>("form");
const fields = element<HTMLFieldSetElement>("fields");
const file = element<HTMLInputElement>("file");
const passphrase = element<HTMLInputElement>("passphrase");
const status = element<HTMLParagraphElement>("status");
const failure = element<HTMLParagraphElement>("failure");
const result = element<HTMLElement>("result");
const save = element<HTMLAnchorElement>("save");

function reset() {
  status.textContent = "";
  failure.textContent = "";
  result.hidden = true;
  if (save.href) URL.revokeObjectURL(save.href);
  save.removeAttribute("href");
}

form.addEventListener("input", reset);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const chosen = file.files?.[0];
  if (!chosen) return;
  reset();
  fields.disabled = true;
  status.textContent = "Checking the passphrase…";
  try {
    const zip = await unlockArchive(chosen, passphrase.value, (step, done) => {
      if (step === "opening") status.textContent = `Unlocking: ${Math.floor(done * 100)}%`;
    });
    passphrase.value = "";
    status.textContent = "";
    save.href = URL.createObjectURL(zip);
    save.download = `${chosen.name.replace(/(\.zip)?\.enc$/i, "")}.zip`;
    result.hidden = false;
    save.focus();
  } catch (error) {
    status.textContent = "";
    failure.textContent = error instanceof UnlockError ? MESSAGES[error.reason] : UNREADABLE;
  } finally {
    fields.disabled = false;
  }
});

// Browsers offer WebCrypto only where they trust the page: a saved file or https.
if (globalThis.crypto?.subtle) fields.disabled = false;
else failure.textContent = UNSUPPORTED;
