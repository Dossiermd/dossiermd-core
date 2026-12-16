import type { LucideIcon } from "lucide-react";
import type { ComponentType } from "react";

// What the hosted console pages plug into (ADR-0063). The console is public; its hosted pages
// (billing, support, feedback, country availability, the agent tabs of Security) live in a private
// extension (DM_CLIENT_EXTENSION) and reach it through the `#extension/admin` import only. In a
// build without an extension that import resolves to src/ee-stub, which registers nothing, so a
// hosted path falls through to the dashboard and its navigation entry is absent. The registry is
// these four lists and nothing
// else: no hosted page is named here.

export type AdminRole = "support" | "admin" | "super_admin";

export interface EeNavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  minRole?: AdminRole;
  /** The `to` of the core entry this one follows, so the full console keeps its order. */
  after?: string;
}

export interface EeRoute {
  path: string;
  Page: ComponentType;
  minRole?: AdminRole;
}

export interface SecurityTabProps {
  onChanged?: () => void;
}

export interface EeSecurityTab {
  key: string;
  label: string;
  Panel: ComponentType<SecurityTabProps>;
  /**
   * An optional count shown on the tab. Called as a hook, once per render of the tab bar, in
   * registry order (the list never changes at runtime). `reload` is handed to every panel as
   * `onChanged`.
   */
  useCount?: () => { count?: number; reload: () => void };
}

/** A hosted card on the Data sources page, under its own heading. */
export interface EeDataSourceSection {
  key: string;
  title: string;
  Panel: ComponentType<{ canWrite: boolean }>;
}

export interface EeAdmin {
  nav: EeNavItem[];
  routes: EeRoute[];
  securityTabs: EeSecurityTab[];
  dataSourceSections: EeDataSourceSection[];
}
