import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * The strip that never goes away: this is a copy, and here is when it was taken.
 *
 * Two things a reader can be wrong about, so both are stated on every page — that nothing
 * they do here changes their records, and how old what they are reading is. When the
 * archive carries no user snapshot (a CLI or operator export) the strip says so too, since
 * that is why the nav shows more than the app did.
 */
import { formatDate } from "@/lib/utils";
import { Lock } from "lucide-react";
import { useBoot } from "~/data/hooks";

export function ArchiveBanner() {
  useFormatPreferences();
  const boot = useBoot();
  if (!boot) return null;
  const { manifest, viewer_context: ctx } = boot;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-primary/20 bg-primary/10 px-4 py-1.5 text-[12.5px] font-medium sm:px-7"
    >
      <Lock className="size-3.5 shrink-0 text-primary" aria-hidden />
      <span>
        Read-only copy of {manifest.family.name} — exported {formatDate(manifest.created_at)}
      </span>
      {!ctx && (
        <span className="text-muted-foreground">
          · exported without a signed-in user; all sections shown
        </span>
      )}
    </div>
  );
}
