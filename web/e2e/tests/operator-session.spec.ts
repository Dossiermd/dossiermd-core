import { registerSessionBoundaryCases } from "./session-boundary.cases";
import { registerReleaseCases } from "./session-release.cases";
registerSessionBoundaryCases("admin");
if (process.env.DM_SESSION_E2E_PROFILE === "release") registerReleaseCases("admin");
