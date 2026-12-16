import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import {
  REGIONS,
  regionForHost,
  regionRedirect,
  setStoredRegionId,
  stampRegionFromQuery,
  storedRegionId,
} from "@/lib/regions";
import { cn } from "@/lib/utils";

/**
 * Data-residency region choice on the AUTH pages (login + register) — the web twin of
 * Android's auth-screen region chips. Each region is an isolated deployment on its own
 * origin, so picking the other region NAVIGATES there (path + query preserved, choice
 * stamped across origins via ?region=). Mounting it also (a) stamps an arriving
 * ?region= param into this origin's storage and (b) honours a remembered preference by
 * auto-redirecting — ONLY between the two known prod origins, so staging/localhost and
 * region-bound flows (invite links etc., which don't render this component) never bounce.
 */
export function RegionSelector() {
  const location = useLocation();
  const current = regionForHost(window.location.host);

  useEffect(() => {
    if (!current) return;
    stampRegionFromQuery(window.location.host, window.location.search);
    const target = regionRedirect(
      window.location.host,
      storedRegionId(),
      location.pathname + location.search,
    );
    if (target) window.location.replace(target);
    // Mount-only: the auth page's origin/preference don't change while it's open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Region-less origins (staging, localhost, previews): nothing to choose.
  if (!current) return null;

  const pick = (id: string) => {
    setStoredRegionId(id);
    if (id === current.id) return;
    const target = regionRedirect(window.location.host, id, location.pathname + location.search);
    if (target) window.location.assign(target);
  };

  return (
    <div
      role="radiogroup"
      aria-label="Data region"
      className="flex items-center justify-center gap-2 text-xs text-muted-foreground"
    >
      <span>Region:</span>
      {REGIONS.map((r) => (
        <button
          key={r.id}
          type="button"
          role="radio"
          aria-checked={r.id === current.id}
          onClick={() => pick(r.id)}
          className={cn(
            "rounded-full border px-2.5 py-0.5 transition-colors",
            r.id === current.id
              ? "border-primary bg-primary/10 font-medium text-primary"
              : "border-border hover:bg-muted",
          )}
        >
          {r.label}
        </button>
      ))}
    </div>
  );
}
