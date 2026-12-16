import type { EeAdmin } from "@/lib/eeRegistry";

// The default `#extension/admin`: no extension pages. A build with an extension resolves the same
// import to the extension's admin/index.ts instead (vite.config.ts, vitest.config.ts).
export const eeAdmin: EeAdmin = { nav: [], routes: [], securityTabs: [], dataSourceSections: [] };
