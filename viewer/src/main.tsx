import { setUserTempUnit } from "@/lib/utils";
import { archiveFormatSource, initializeViewerFormat } from "~/data/format";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "~/App";
import { bootOrNull, drainDeliverQueue } from "~/data/loader";
import { applyStoredTheme } from "~/shell/theme";
import "~/index.css";

// FIRST, before anything reads the archive: the data files are classic scripts that ran
// BEFORE this bundle (index.html loads them with `defer`, in order), pushing themselves onto
// a queue. Take what is already there and replace the queue with a live sink, so anything
// loaded later — every shard the app asks for — lands the same way.
drainDeliverQueue();

// The archive has no account and no server to ask, so light/dark follows the reader's stored
// choice, else the OS. Toggling the `.dark` class swaps the whole imported token set
// (web/src/index.css) in one go; the CSS carries a two-value fallback for the paint that
// happens before this runs.
applyStoredTheme();

// How dates and temperatures render is an account preference in the app — and the archive
// carries the exporting user's snapshot of it, so the copy reads the way the app did. These
// are module-level in web's lib/utils (web's AuthProvider sets them from /me); here the
// archive is the source. No snapshot (a CLI/operator export) = the family owner's country,
// zone and styles from the manifest, else device defaults.
const boot = bootOrNull();
const context = boot?.viewer_context ?? null;
initializeViewerFormat(archiveFormatSource(boot));
setUserTempUnit(context?.user.temperature_unit);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
