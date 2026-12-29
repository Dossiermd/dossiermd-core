import { bootstrapCapability, openPastedLinks } from "./bootstrap/capability";

// Capture a mailed capability, clear it from history and start its one open BEFORE loading
// React, session probes or any application code.
bootstrapCapability();
openPastedLinks();
void import("./bootstrap");
