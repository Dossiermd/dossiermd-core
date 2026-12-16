import { Link } from "react-router-dom";
import { recapGroups, type RecapItem } from "@/lib/onboardingRecap";

export const RECAP_EMPTY =
  "Nothing was saved this time. You can add anything later from the menu.";

/** What the wizard saved this run, grouped by kind, each with an "Open" link. `onOpen` runs when a
 *  link is followed so the wizard can close over the page it is opening. */
export function Recap({ items, onOpen }: { items: RecapItem[]; onOpen: () => void }) {
  const groups = recapGroups(items);
  if (groups.length === 0) {
    return <p className="rounded-xl border bg-card p-5 text-center text-sm">{RECAP_EMPTY}</p>;
  }
  return (
    <div className="space-y-4 text-left">
      {groups.map((g) => (
        <section key={g.title} aria-label={g.title}>
          <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            {g.title}
          </h3>
          <ul className="space-y-1.5">
            {g.items.map((item, i) => (
              <li
                key={`${item.kind}:${item.id ?? i}`}
                className="flex items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2 text-sm"
              >
                <span className="min-w-0 truncate">{item.label}</span>
                <Link
                  to={item.href}
                  onClick={onOpen}
                  aria-label={`Open ${item.label}`}
                  className="shrink-0 font-medium text-primary underline-offset-2 hover:underline"
                >
                  Open
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
