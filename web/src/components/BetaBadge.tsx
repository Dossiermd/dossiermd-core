import { Badge } from "@/components/ui/badge";

// Twins: Android ui/BetaBadge.kt ↔ iOS UI/BetaBadge.swift.
// Foreground text on the ochre tint (AA), as Android StatusTag does: the `warning` variant's own
// `text-ochre` is 4.34:1 on its tint. `cn`'s tailwind-merge drops `text-ochre` for this class.
export function BetaBadge() {
  return (
    <Badge variant="warning" className="text-foreground" role="note" aria-label="Beta">
      Beta
    </Badge>
  );
}
