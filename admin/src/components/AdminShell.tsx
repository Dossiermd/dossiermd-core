import {
  Activity,
  FlagTriangleRight,
  Gauge,
  LayoutDashboard,
  LogOut,
  Mail,
  Moon,
  Plug,
  ScrollText,
  Shield,
  ShieldAlert,
  Sun,
  Trash2,
  UserRound,
  Users,
} from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { SecopsHealthBanner } from "@/components/SecopsHealthBanner";
import { Badge, Button, cx } from "@/components/ui";
import type { EeNavItem } from "@/lib/eeRegistry";
import { useAuth } from "@/providers/AuthProvider";
import { eeAdmin } from "#extension/admin";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";

const CORE_NAV: EeNavItem[] = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard },
  { to: "/security", label: "Security", icon: ShieldAlert, minRole: "admin" as const },
  { to: "/observability", label: "Observability", icon: Gauge },
  { to: "/email-in", label: "Email in", icon: Mail },
  { to: "/users", label: "Patient users", icon: Users },
  { to: "/erasures", label: "Erasures", icon: Trash2, minRole: "admin" as const },
  { to: "/flags", label: "Feature flags", icon: FlagTriangleRight },
  { to: "/integrations", label: "Integrations", icon: Plug },
  { to: "/audit", label: "Audit log", icon: ScrollText },
  { to: "/data-sources", label: "Data sources", icon: Activity },
  { to: "/admins", label: "Admins", icon: Shield, minRole: "super_admin" as const },
  { to: "/account", label: "Your account", icon: UserRound },
];

// The hosted entries slot in after the core entry they name; none in a build without an extension.
export function withHostedNav(core: EeNavItem[], hosted: EeNavItem[]): EeNavItem[] {
  const out = [...core];
  for (const item of hosted) {
    const at = out.findIndex((entry) => entry.to === item.after);
    out.splice(at < 0 ? out.length : at + 1, 0, item);
  }
  return out;
}

const NAV = withHostedNav(CORE_NAV, eeAdmin.nav);

export const ROLE_RANK: Record<string, number> = { support: 0, admin: 1, super_admin: 2 };

function useTheme() {
  const [dark, setDark] = useState(() => !document.documentElement.classList.contains("light"));
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    document.documentElement.classList.toggle("light", !dark);
  }, [dark]);
  return { dark, toggle: () => setDark((d) => !d) };
}

export function AdminShell({ children }: { children: ReactNode }) {
  const { admin, logout } = useAuth();
  const { dark, toggle } = useTheme();
  const rank = admin ? ROLE_RANK[admin.role] : 0;

  return (
    <div className="flex min-h-screen">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-border bg-card px-3 py-5 sm:flex">
        <div className="mb-6 flex items-center gap-2 px-2">
          <BrandMark boxed size={32} />
          <div className="leading-tight">
            <div className="text-sm font-semibold">DossierMD</div>
            <div className="text-xs text-muted-foreground">Operator console</div>
          </div>
        </div>
        <nav className="flex flex-1 flex-col gap-1">
          {NAV.filter((n) => !n.minRole || rank >= ROLE_RANK[n.minRole]).map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.to === "/"}
              className={({ isActive }) =>
                cx(
                  "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition",
                  isActive ? "bg-primary/10 text-primary" : "hover:bg-muted",
                )
              }
            >
              <n.icon className="size-4" />
              {n.label}
            </NavLink>
          ))}
        </nav>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-6">
          {/* Mobile nav (horizontal scroll) */}
          <nav className="flex gap-1 overflow-x-auto sm:hidden">
            {NAV.filter((n) => !n.minRole || rank >= ROLE_RANK[n.minRole]).map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                end={n.to === "/"}
                className={({ isActive }) =>
                  cx(
                    "whitespace-nowrap rounded-md px-2.5 py-1.5 text-xs font-medium",
                    isActive ? "bg-primary/10 text-primary" : "hover:bg-muted",
                  )
                }
              >
                {n.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3">
            {admin && (
              <div className="hidden text-right sm:block">
                <div className="text-sm font-medium leading-tight">{admin.display_name}</div>
                <Badge tone="primary">{admin.role.replace("_", " ")}</Badge>
              </div>
            )}
            <Button variant="ghost" className="px-2" onClick={toggle} aria-label="Toggle theme">
              {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </Button>
            <Button variant="outline" onClick={logout}>
              <LogOut className="size-4" /> Sign out
            </Button>
          </div>
        </header>
        <SecopsHealthBanner />
        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6">{children}</main>
        <footer className="mx-auto w-full max-w-6xl px-4 pb-6 text-xs text-muted-foreground sm:px-6">
          <a href="/THIRD-PARTY-LICENSES.txt" target="_blank" rel="noreferrer" className="underline">
            Third-party licences
          </a>
        </footer>
      </div>
    </div>
  );
}

export function PageHeader({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-2xl font-bold">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-muted-foreground">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}
