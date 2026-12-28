import { ActionRow, Callout, HelpAction, HelpLink, Steps } from "../components";
import { useHelpChrome } from "../context";
import type { HelpArticle } from "../types";

function RecoverySupportAction() {
  const { isRouteEnabled } = useHelpChrome();
  return isRouteEnabled?.("/support") !== true ? null : (
    <HelpAction to="/support" variant="outline">Open Support</HelpAction>
  );
}

// Twins: Android ui/help/HelpContent.kt ↔ iOS Help/HelpContentB.swift.
export const articles: HelpArticle[] = [
  {
    slug: "portable-archive",
    category: "backup-export",
    title: "Download a portable archive",
    summary: "Download a readable ZIP with your records, files and an offline viewer.",
    keywords: ["archive", "zip", "portable", "gdpr", "longevity", "download", "your data", "offline viewer", "fhir"],
    appRoute: "/your-data",
    related: ["export-import", "backup-restore"],
    Body: () => (
      <>
        <p>
          The <strong>portable archive</strong> is a readable copy of your family's records and
          files. Archive contents depend on your current access. Health-history questionnaires and
          private journals are included only when you can access them. Use it to keep a long-term
          copy or move your data to another system. Find it on the{" "}
          <HelpLink to="/your-data">Your data</HelpLink> page (in the <strong>Data</strong> menu).
        </p>
        <Steps>
          {[
            <p>
              Go to the <HelpLink to="/your-data">Your data</HelpLink> page (in the <strong>Data</strong> menu).
            </p>,
            <p>
              Choose <strong>Download my archive</strong>.
            </p>,
            <p>Save the file somewhere safe — a personal drive, a backup disk, or cloud storage you trust.</p>,
          ]}
        </Steps>
        <h2>What's inside</h2>
        <p>The ZIP is decrypted and human-readable, and contains:</p>
        <ul>
          <li>
            A self-contained <strong>offline viewer</strong> (<code>index.html</code>) — open it by
            double-clicking it in a browser, without a server or internet connection. It provides
            read-only pages and charts for the archived data, explains any viewing limitations, and
            respects the features you've hidden, with a control to reveal permitted data. That
            control cannot reveal data omitted because of access permissions.
          </li>
          <li>
            <strong>Structured JSON</strong> — one file per resource (people, relationships, records,
            measurements, events, documents, lab panels, supplements).
          </li>
          <li>
            Your <strong>raw uploaded files</strong> in their original format, plus profile photos
            and any meal photos you took.
          </li>
          <li>A <strong>FHIR bundle</strong> for moving into other health software.</li>
        </ul>
        <Callout kind="tip">
          <p>
            The archive is decrypted and includes records marked private or excluded from processing.
            Health-history questionnaires and private journals are included only when you have access to them. Store the ZIP somewhere
            only authorised people can reach.
          </p>
        </Callout>
        <p>In a family that holds its own keys, only your device can read the words of your journal. DossierMD adds them to your archive on your device, after the download. Another person's archive never contains them. If this device cannot open some entries, the app tells you.</p>
        <p>An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered.</p>
        <p>The protected download is an encrypted .enc file. To open it, use the unlock page on a computer: it gives you back the ZIP, with no internet and no DossierMD server. Save the page from Your data and keep it with the file.</p>
        <p>Your server's operator may enable archive upload after the required security checks. It appears only when available to your account.</p>
        <p>Archive merge is additive and is not encrypted-backup restore.</p>
        <ActionRow>
          <HelpAction to="/your-data">Open Your data</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "export-import",
    category: "backup-export",
    title: "Export your data",
    summary: "Get a readable JSON or FHIR copy of your data.",
    keywords: ["export", "json", "fhir", "readable", "transfer", "your data"],
    appRoute: "/your-data",
    related: ["portable-archive", "backup-restore"],
    Body: () => (
      <>
        <p>Your archive includes structured JSON files and a FHIR bundle. For a simpler feed without original files, self-hosters and developers can use the export API or CLI.</p>
        <h2>Advanced — JSON and FHIR</h2>
        <p>JSON includes people, relationships, medical records and document metadata, without original file bytes.</p>
        <p>FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.</p>
        <p>A note's DocumentReference is a mapped medical record, not an uploaded document's metadata or file. Neither feed promises all modern measurements, regimen, nutrition, workout or journal domains. FHIR is an interchange bundle, not a guarantee that every domain maps to FHIR, and carries no conformance guarantee.</p>
        <p>API: <code>{"GET /families/{id}/export?fmt=json|fhir"}</code></p>
        <p>CLI: <code>{"dossiermd export --family <id> --format json"}</code> or <code>{"dossiermd export --family <id> --format fhir"}</code>.</p>
        <p>Interactive HTTP API callers need X-Step-Up-Token from recent identity confirmation. The CLI is an operator route and does not need a browser receipt. Every readable export is audited.</p>
        <ActionRow>
          <HelpAction to="/your-data">Open Your data</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "backup-restore",
    category: "backup-export",
    title: "Encrypted backup and restore",
    summary: "Keep sensitive fields encrypted in a disaster-recovery backup, restored with its matching recovery phrase.",
    keywords: ["backup", "restore", "encrypted", "ciphertext", "recovery phrase", "disaster recovery", "cli"],
    appRoute: "/your-data",
    related: ["portable-archive", "recovery-and-access"],
    Body: () => (
      <>
        <p>
          An <strong>encrypted backup</strong> restores a family's records after a server loss or
          rebuild. Sensitive fields stay <strong>encrypted</strong> during backup; operational
          metadata is included in readable form. Family backups do not include login accounts.
        </p>
        <p>An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.</p>
        <p>You can download and read your archive yourself. Restoring an encrypted backup requires an instance operator and the matching recovery phrase. You cannot upload a backup to restore it yourself.</p>
        <h2>How restore works</h2>
        <p>
          To restore, you supply the <strong>recovery phrase that matches the backup</strong>. The
          phrase unlocks a recovery copy of your family's encryption key and protects it under the new instance's key, so the
          original server key is never needed. Record ids are preserved during restore, which is what keeps
          the encrypted fields readable.
        </p>
        <Callout kind="warning">
          <p>
            An encrypted backup cannot be restored without its matching recovery phrase. See{" "}
            <HelpLink to="/help/recovery-and-access">recovery and access</HelpLink> to keep yours safe.
          </p>
        </Callout>
        <h2>Choose a backup or export format</h2>
        <ul>
          <li>
            <strong>Encrypted backup</strong> — same-version disaster recovery; stays encrypted; needs the
            recovery phrase to restore.
          </li>
          <li>
            <strong><HelpLink to="/help/portable-archive">Portable archive</HelpLink></strong> — best for
            moving across versions and keeping a readable long-term copy.
          </li>
          <li>
            <strong><HelpLink to="/help/export-import">Export</HelpLink></strong> — a readable JSON/FHIR feed
            for other tools.
          </li>
        </ul>
        <p>
          Choose <strong>Download encrypted backup</strong> on <strong>Your data</strong>. Operators
          can also use the <code>dossiermd backup</code> and <code>restore</code> commands to manage
          recovery and scheduled backups.
        </p>
        <p>For instructions, open Support if it is available on your instance. Do not send recovery phrases, archive passphrases or medical files in a support ticket.</p>
        <ActionRow>
          <HelpAction to="/your-data">Open Your data</HelpAction>
          <RecoverySupportAction />
        </ActionRow>
      </>
    ),
  },
];
