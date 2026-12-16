import { rasterBlob } from "@/lib/fileSafety";
import { useQuery } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { foodSourceLabel, formatServing, isApprox } from "@/lib/nutrition";
import type { FoodEntry, NutritionUnits } from "@/lib/types";

/**
 * One row of the food diary — the ONE place a logged food is rendered, so the "Approx"
 * marker and the plate photo can't drift between the day view and anywhere else that
 * lists foods. (Android and iOS each have their own single `FoodEntryRow`; this is the
 * web twin of that structure.)
 */
export function FoodEntryRow({
  familyId,
  entry,
  units,
  onDelete,
}: {
  familyId: string;
  entry: FoodEntry;
  units: NutritionUnits;
  onDelete: (id: string) => void;
}) {
  const approx = isApprox(entry.source);
  return (
    <div className="flex items-center justify-between gap-2 rounded-md py-1.5 pl-[42px] hover:bg-muted/60">
      <div className="flex min-w-0 items-center gap-2">
        {entry.meal_photo_id && (
          <MealPhotoThumb familyId={familyId} photoId={entry.meal_photo_id} name={entry.name} />
        )}
        <div className="min-w-0">
          <p className="flex items-center gap-1.5 truncate text-[13px] font-medium">
            <span className="truncate">{entry.name}</span>
            {approx && (
              // Text, never colour alone — high-contrast mode is binding. The accessible
              // name carries the whole provenance sentence, not just "Approx".
              <Badge
                variant="outline"
                className="shrink-0 px-1.5 py-0 text-[10px] font-normal"
                aria-label={foodSourceLabel(entry.source, Boolean(entry.meal_photo_id))}
              >
                Approx
              </Badge>
            )}
          </p>
          <p className="truncate text-[11.5px] text-muted-foreground">
            {formatServing(entry.quantity, entry.serving_unit, units)}
            {entry.brand ? ` · ${entry.brand}` : ""}
          </p>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <span className="text-[13px] tabular-nums text-muted-foreground">
          {Math.round(entry.nutrients.calories)}
        </span>
        <WriteGate>
          <Button
            variant="ghost"
            size="icon"
            className="size-7"
            aria-label="Remove"
            onClick={() => onDelete(entry.id)}
          >
            <Trash2 className="size-4" />
          </Button>
        </WriteGate>
      </div>
    </div>
  );
}

/** The plate this row was estimated from. Authenticated, so it is fetched as a blob and
 *  rendered from an object URL — the MemberAvatar pattern. */
function MealPhotoThumb({
  familyId,
  photoId,
  name,
}: {
  familyId: string;
  photoId: string;
  name: string;
}) {
  const photo = useQuery({
    queryKey: ["meal-photo", familyId, photoId],
    queryFn: () => api.getMealPhoto(familyId, photoId),
    staleTime: 5 * 60_000,
  });
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    const source = photo.data;
    if (!source) {
      setUrl(null);
      return;
    }
    let cancelled = false;
    let objectUrl: string | null = null;
    setUrl(null);
    const clear = () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl); setUrl(null); };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    void rasterBlob(source).then((safe) => {
      if (cancelled || !safe) return;
      objectUrl = URL.createObjectURL(safe);
      setUrl(objectUrl);
    });
    return () => { clear(); window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); };
  }, [photo.data]);

  if (!url) return null;
  return (
    <img
      src={url}
      alt={`Photo of ${name}`}
      className="size-8 shrink-0 rounded object-cover"
    />
  );
}
