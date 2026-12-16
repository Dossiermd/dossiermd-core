import { useCallback, useState } from "react";
import Cropper, { type Area } from "react-easy-crop";
import "react-easy-crop/react-easy-crop.css";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/feedback";

const OUTPUT_SIZE = 512; // square output; the avatar shows it in a circle

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.addEventListener("load", () => resolve(img));
    img.addEventListener("error", () => reject(new Error("could not load image")));
    img.src = src;
  });
}

/** Crop the source image to `area` (source pixels) into a square JPEG blob. */
async function cropToBlob(src: string, area: Area): Promise<Blob> {
  const image = await loadImage(src);
  const canvas = document.createElement("canvas");
  canvas.width = OUTPUT_SIZE;
  canvas.height = OUTPUT_SIZE;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("no canvas context");
  // A fresh canvas is transparent; JPEG has no alpha, so transparent PNG regions would
  // flatten onto BLACK. Paint an opaque white base first so they flatten onto white (the
  // avatar is circle-masked everywhere it renders, and white reads cleanly in light/dark).
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, OUTPUT_SIZE, OUTPUT_SIZE);
  ctx.drawImage(image, area.x, area.y, area.width, area.height, 0, 0, OUTPUT_SIZE, OUTPUT_SIZE);
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("crop failed"))),
      "image/jpeg",
      0.9,
    ),
  );
}

/**
 * Lets the user pan/zoom an image within a circular crop before upload, so it
 * fits the avatar. Produces a square 512×512 JPEG blob.
 */
export function PhotoCropDialog({
  src,
  open,
  onOpenChange,
  onSave,
  saving = false,
}: {
  src: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSave: (blob: Blob) => void;
  saving?: boolean;
}) {
  const [crop, setCrop] = useState({ x: 0, y: 0 });
  const [zoom, setZoom] = useState(1);
  const [area, setArea] = useState<Area | null>(null);
  const onCropComplete = useCallback((_a: Area, pixels: Area) => setArea(pixels), []);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="overflow-hidden">
        <DialogHeader>
          <DialogTitle>Position photo</DialogTitle>
          <DialogDescription>
            Drag to reposition and slide to zoom. The circle is how it’ll appear.
          </DialogDescription>
        </DialogHeader>
        <div className="relative mt-2 h-72 w-full overflow-hidden rounded-md bg-muted">
          <Cropper
            image={src}
            crop={crop}
            zoom={zoom}
            aspect={1}
            cropShape="round"
            showGrid={false}
            onCropChange={setCrop}
            onZoomChange={setZoom}
            onCropComplete={onCropComplete}
          />
        </div>
        <div className="mt-3 flex items-center gap-3">
          <span className="text-xs text-muted-foreground">Zoom</span>
          <input
            type="range"
            min={1}
            max={3}
            step={0.01}
            value={zoom}
            onChange={(e) => setZoom(Number(e.target.value))}
            className="flex-1 accent-primary"
            aria-label="Zoom"
          />
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving}>
            Cancel
          </Button>
          <Button
            disabled={!area || saving}
            onClick={async () => {
              if (area) onSave(await cropToBlob(src, area));
            }}
          >
            {saving && <Spinner className="size-4 text-primary-foreground" />} Save photo
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
