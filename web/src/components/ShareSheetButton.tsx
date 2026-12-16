import { Share2 } from "lucide-react";
import { Button } from "@/components/ui/button";

/**
 * The system share sheet for a sealed link (ADR-0061: Copy and the share sheet are the
 * only ways a sealed link leaves this device). Renders nothing where the browser has no share
 * sheet. The URL is handed to the operating system only, never to DossierMD.
 */
export function ShareSheetButton({ url, label = "Share…" }: { url: string; label?: string }) {
  if (typeof navigator === "undefined" || typeof navigator.share !== "function") return null;
  return (
    <Button
      type="button"
      variant="outline"
      className="h-auto w-full whitespace-normal"
      onClick={() => {
        // A dismissed sheet rejects with AbortError: nothing to report.
        navigator.share({ url }).catch(() => undefined);
      }}
    >
      <Share2 /> {label}
    </Button>
  );
}
