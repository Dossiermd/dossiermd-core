import { ActionRow, Callout, HelpAction, HelpLink, IntegrationMatrix, Steps } from "../components";
import type { HelpArticle } from "../types";

export const articles: HelpArticle[] = [
  {
    slug: "integrations-overview",
    category: "integrations",
    title: "Integrations: what is supported where",
    summary: "Compare common import, sync and viewing capabilities across the web, Android and iOS apps.",
    keywords: [
      "integrations",
      "supported",
      "matrix",
      "comparison",
      "platforms",
      "web",
      "android",
      "ios",
      "import",
      "sync",
    ],
    appRoute: "/integrations",
    related: ["import-measurements", "food-databases", "health-connect"],
    Body: () => (
      <>
        <p>
          DossierMD can import health data from files and connected devices. File imports are
          parsed on your DossierMD server, food lookups use its local catalog, and the phone apps
          read Apple Health or Health Connect on your device. Availability also depends on the
          features enabled for your account.
        </p>
        <IntegrationMatrix
          rows={[
            {
              name: "Measurement file import (generic CSV)",
              web: "yes",
              android: "yes",
              ios: "yes",
              notes: "Upload a readings file into a person's measurements.",
            },
            {
              name: "Health data import (7 platform export formats)",
              web: "yes",
              android: "yes",
              ios: "yes",
              notes:
                "Apple Health, Google Fit, Fitbit, Garmin, Dexcom, LibreView and generic CSV " +
                "export files. Parsed on your own server; no credentials needed.",
            },
            {
              name: "LibreView (FreeStyle Libre CGM)",
              web: "partial",
              android: "yes",
              ios: "yes",
              notes:
                "Android and iOS pull readings on-device and protect the LibreView password in " +
                "the device Keystore or Keychain. Android can sync in the background; iOS syncs " +
                "while the app is open. Web supports LibreView history-file imports.",
            },
            {
              name: "Barcode scanning (food)",
              web: "partial",
              android: "yes",
              ios: "yes",
              notes: "Both phone apps support camera scanning; on web, scan or enter the code.",
            },
            {
              name: "Open Food Facts / USDA food databases",
              web: "yes",
              android: "yes",
              ios: "yes",
              notes: "Operators import the catalog; all apps search it without external lookup requests.",
            },
            {
              name: "ICD-10 / SNOMED code sets",
              web: "yes",
              android: "yes",
              ios: "yes",
              notes: "Operator-run admin import; powers coded-condition search.",
            },
            {
              name: "Apple Health / Health Connect (on-device sync)",
              web: "no",
              android: "yes",
              ios: "yes",
              notes: "The phone reads the hub on-device and sends only readings — no credentials.",
            },
            {
              name: "Device / wearable batch sync (API)",
              web: "no",
              android: "yes",
              ios: "yes",
              notes: "The phone apps push Health Connect / HealthKit readings over this endpoint.",
            },
            {
              name: "DICOM imaging viewer",
              web: "yes",
              android: "partial",
              ios: "partial",
              notes: "All apps render supported slices in-app. Web also has an advanced Cornerstone viewer; native apps offer download for unsupported formats.",
            },
            {
              name: "Physician share / report links",
              web: "yes",
              android: "yes",
              ios: "yes",
              notes: "Time-boxed links for documents and a person's profile report.",
            },
          ]}
        />
        <p>
          For file imports, see <HelpLink to="/help/import-measurements">Import
          health data (CSV and devices)</HelpLink>. To learn how food search and barcodes work, read{" "}
          <HelpLink to="/help/food-databases">Food databases</HelpLink>.
        </p>
        <ActionRow>
          <HelpAction to="/integrations">Open integrations</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "import-measurements",
    category: "integrations",
    title: "Import health data (CSV and devices)",
    summary: "Import a CSV or platform export, review the readings before saving, and keep track of their source.",
    keywords: [
      "import",
      "csv",
      "measurements",
      "readings",
      "apple health",
      "google fit",
      "libreview",
      "batch",
      "health data source",
      "device",
    ],
    appRoute: "/import-data",
    related: ["integrations-overview", "health-connect", "food-databases"],
    Body: () => (
      <>
        <p>
          You can import a file of readings into a person's measurements, including history from
          a glucose meter, a scale's app, or a platform export. The file is parsed on your DossierMD
          server, and sensitive reading values are encrypted when stored.
        </p>
        <h2>Import a CSV or export file</h2>
        <p>
          Open the <HelpLink to="/import-data">Import data</HelpLink> page (in the{" "}
          <strong>Data</strong> menu) and drop your export onto the page, or choose it from your
          files.
        </p>
        <Steps>
          {[
            <p>Drop the file on the page — or, on a phone, tap <em>Choose a health export</em>.</p>,
            <p>DossierMD reads it and shows you a preview <strong>before anything is saved</strong>:
              how many readings are new, how many you already have, how many it could not read, the
              dates they cover, and each metric's value range and unit — so a pounds-for-kilograms
              mis-read is visible before you commit to it.</p>,
            <p>Check the person the readings belong to, then press the import button. It names the
              exact number it is about to save.</p>,
            <p>Re-importing is safe. Readings you already have are skipped, not duplicated, so you
              can re-run a file after fixing a few rows in it.</p>,
          ]}
        </Steps>
        <p>
          Seven export formats are recognised: <strong>Apple Health</strong> (export.zip),{" "}
          <strong>Google Fit</strong> (Takeout), <strong>Fitbit</strong> (Takeout),{" "}
          <strong>Garmin Connect</strong> (a per-metric CSV), <strong>Dexcom Clarity</strong>,{" "}
          <strong>LibreView</strong> glucose history, and a <strong>generic CSV</strong> — which
          needs a metric column, a value column, and a date or timestamp column; units and notes are
          optional, and blood pressure can be written as "120/80".
        </p>
        <Callout kind="tip">
          <p>
            Unknown metric names become custom metrics named after the column, so nothing is dropped
            just because it does not match a built-in type.
          </p>
        </Callout>
        <h2>Where a health data source comes from</h2>
        <p>
          You do not register sources by hand. The first time you import a file for a person,
          DossierMD creates a health data source for that person and that format — "Apple Health ·
          file import", say — and stamps every reading from the file with it. Import that format
          again and the readings join the same source, so its reading count and last-import date
              stay up to date. Sources created for you this
          way appear under <strong>Where your readings come from</strong> on the Import data page,
          alongside any phone or wearable that syncs.
        </p>
        <h2>The batch endpoint and the phone apps</h2>
        <p>
          The Android and iOS apps can also send readings from Health Connect and Apple Health
          directly to DossierMD. File imports provide another way to add history or data your phone
          cannot access. See{" "}
          <HelpLink to="/help/health-connect">Apple Health and Health Connect</HelpLink> for how
          that live path works.
        </p>
        <ActionRow>
          <HelpAction to="/import-data">Open Import data</HelpAction>
          <HelpAction to="/integrations" variant="outline">View integrations</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "food-databases",
    category: "integrations",
    title: "Food databases (Open Food Facts, USDA)",
    summary: "Food search and barcode lookups use the catalog on your DossierMD server.",
    keywords: [
      "food",
      "nutrition",
      "open food facts",
      "off",
      "usda",
      "fooddata central",
      "catalog",
      "barcode",
      "search",
      "database",
    ],
    appRoute: "/nutrition",
    related: ["integrations-overview", "import-measurements"],
    Body: () => (
      <>
        <p>
          When you log food, the search box looks up products in a local food catalog that lives on
          your own server. Out of the box it ships a small set of common foods, and an operator can
          grow it to millions of items by bulk-importing public databases.
        </p>
        <h2>Where the data comes from</h2>
        <p>
          The two supported sources are <strong>Open Food Facts</strong> (community product data,
          including packaged goods and barcodes) and <strong>USDA FoodData Central</strong> (detailed
          nutrient data). An operator or admin downloads a dump and imports it once; from then on it
          is part of your catalog. Both sources normalise to a per-100g serving, and your client
          scales it by how much you actually ate.
        </p>
        <Callout kind="note">
          <p>
            Importing is an operator task, run from the Admin panel or the command line. Everyday
            users just search a catalog that is already populated.
          </p>
        </Callout>
        <h2>Search and barcode privacy</h2>
        <p>
          Searching for a food and scanning a barcode both read your local
          database. There is <strong>no per-lookup call to any external service</strong>, so what you
          search or scan is not sent to a food-data provider. A scanned barcode resolves against the same local
          catalog the search uses.
        </p>
        <p>
          On Android and iOS the camera scans barcodes directly; on the web you can scan on supported browsers
          or type the code in. Either way the result prefills a food so you can adjust the amount and
          save.
        </p>
        <ActionRow>
          <HelpAction to="/nutrition">Open nutrition</HelpAction>
        </ActionRow>
      </>
    ),
  },
  {
    slug: "health-connect",
    category: "integrations",
    title: "Apple Health and Health Connect",
    summary: "Sync readings from your phone's health store, with permissions you control.",
    keywords: [
      "apple health",
      "healthkit",
      "health connect",
      "google fit",
      "wearable",
      "steps",
      "vitals",
      "on-device",
      "companion",
      "sync",
    ],
    appRoute: "/integrations",
    related: ["integrations-overview", "import-measurements"],
    Body: () => (
      <>
        <Callout kind="note">
          <p>
            On-device sync is implemented in the <strong>Android</strong> and <strong>iOS</strong>
            apps. The web app supports file imports from these platforms; see{" "}
            <HelpLink to="/help/import-measurements">Import health data (CSV and devices)</HelpLink>.
          </p>
        </Callout>
        <p>
          Apple Health (HealthKit) and Android's Health Connect are the hubs where your phone collects
          steps, heart rate, weight, sleep and more from apps and wearables. The DossierMD phone apps
          read the types you authorise and send them to your DossierMD record. Android supports
          background sync; iOS syncs when you open the app or choose <strong>Sync now</strong>.
        </p>
        <h2>The privacy model</h2>
        <p>
          The app reads Health Connect or HealthKit{" "}
          <strong>on the phone itself</strong> and pushes only the resulting readings to your own
          backend over the batch endpoint. There is <strong>no server-side cloud pull</strong> of
          your health platform: the server never holds Apple or Google credentials and never reaches
          out to those accounts on its own.
        </p>
        <p>
          Readings travel to DossierMD over an encrypted connection. The server then encrypts
          sensitive values under your family's key before storing them. Your phone's health-store
          permissions control which types DossierMD can read.
        </p>
        <h2>Bringing older history in</h2>
        <p>
          The first phone sync requests up to a year of available history, subject to the platform's
          permissions and the data in your health store. For older history, most platforms can export
          a file. Apple Health produces an export.zip, Google Fit
          exports through Takeout, and many devices export CSVs. Drop any of those on the Import data
          page and the readings flow straight into the right person.
        </p>
        <ActionRow>
          <HelpAction to="/integrations">View integrations</HelpAction>
          <HelpAction to="/import-data" variant="outline">Import a file instead</HelpAction>
        </ActionRow>
      </>
    ),
  },
];
