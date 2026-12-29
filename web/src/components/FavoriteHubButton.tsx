import { useMutation } from "@tanstack/react-query";
import { Star } from "lucide-react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { isHubFavorite, toggleHubFavorite } from "@/lib/hubEditor";
import { HUB_STAR_NEEDS_KEY, useHubFavoriteAliases } from "@/lib/useHubs";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

/**
 * The star for a hub (`me.favorite_hubs` holds HUB ids — UUID or virtual). A star
 * saved before hubs holds a condition RECORD id; it still lights the record's first hub, and
 * un-starring clears both. Starred hubs surface as the nav's "Shortcuts" group.
 */
export function FavoriteHubButton({ hubId, className }: { hubId: string; className?: string }) {
  const { user, refreshUser } = useAuth();
  const { activeUnit } = useUnit();
  const favs = user?.favorite_hubs ?? [];
  const resolved = useHubFavoriteAliases(activeUnit?.id ?? "", favs, hubId);
  const canonicalId = resolved.aliases.get(hubId) ?? hubId;
  const aliases = [...resolved.aliases].filter(([, id]) => id === canonicalId).map(([id]) => id);
  const favorite = isHubFavorite(favs, canonicalId, aliases);
  // Unstarring removes only the ids known to be this hub, so it never needs the key.
  const needsKey = resolved.needsKey && !favorite;
  const label = resolved.failed ? "Try again to load shortcuts" : needsKey ? HUB_STAR_NEEDS_KEY : favorite ? "Remove from shortcuts" : "Add to shortcuts";
  const toggle = useMutation({
    mutationFn: () => api.updateProfile({ favorite_hubs: toggleHubFavorite(favs, canonicalId, aliases) }),
    onSuccess: () => refreshUser(),
    onError: () => toast.error("Could not update shortcuts."),
  });
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={favorite}
      disabled={toggle.isPending || resolved.loading}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        if (resolved.failed) resolved.retry();
        else if (needsKey) {
          toast.info(HUB_STAR_NEEDS_KEY);
          resolved.retry(); // The key may have arrived since the stars were read.
        }
        else toggle.mutate();
      }}
      className={cn(
        "grid size-8 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
        favorite && "text-ochre hover:text-ochre",
        className,
      )}
    >
      <Star className={cn("size-4", favorite && "fill-current")} />
    </button>
  );
}
