import { QrCode } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { CONNECTION_COPY } from "@/lib/pairing";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";

// `window.BarcodeDetector` is declared (globally) in AddFoodDialog.tsx; reused here.

/**
 * Scan a QR code with the device camera and hand the decoded text back. Uses the native
 * `BarcodeDetector` where available (fast), else lazily loads ZXing — the same dual-path
 * approach as the nutrition barcode scanner. In-app only: the caller decides what the
 * decoded string means (here, a family-pairing code).
 */
export function ScanQrDialog({
  onResult,
  trigger,
  onManual,
}: {
  onResult: (text: string) => void;
  trigger?: ReactNode;
  onManual?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [scanning, setScanning] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const rafRef = useRef<number | null>(null);
  // Twins: native BarcodeScanner ScanGeneration; retiring a scan also retires late detections.
  const scanGeneration = useRef(0);
  const controlsRef = useRef<{ stop: () => void } | null>(null);

  const stop = () => {
    scanGeneration.current++;
    if (rafRef.current != null) cancelAnimationFrame(rafRef.current);
    rafRef.current = null;
    controlsRef.current?.stop();
    controlsRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setScanning(false);
  };

  const onDecoded = (hit: string, generation: number) => {
    if (generation !== scanGeneration.current) return;
    stop();
    setOpen(false);
    onResult(hit);
  };

  const start = async () => {
    const generation = ++scanGeneration.current;
    const current = () => generation === scanGeneration.current;
    if (!navigator.mediaDevices?.getUserMedia) {
      toast.error("Camera not available on this device.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
      });
      if (!current()) { stream.getTracks().forEach(track => track.stop()); return; }
      streamRef.current = stream;
      setScanning(true);
      const video = videoRef.current;
      if (!video) { stop(); return; }
      if (window.BarcodeDetector) {
        const detector = new window.BarcodeDetector({ formats: ["qr_code"] });
        video.srcObject = stream;
        await video.play();
        if (!current()) return;
        const tick = async () => {
          if (!current() || !streamRef.current) return;
          try {
            const found = await detector.detect(video);
            const hit = found[0]?.rawValue;
            if (hit && current()) return onDecoded(hit, generation);
          } catch {
            /* transient — keep scanning */
          }
          if (current()) rafRef.current = requestAnimationFrame(() => void tick());
        };
        rafRef.current = requestAnimationFrame(() => void tick());
      } else {
        const { BrowserMultiFormatReader } = await import("@zxing/browser");
        if (!current() || !streamRef.current) return;
        const reader = new BrowserMultiFormatReader();
        const controls = await reader.decodeFromStream(stream, video, (result) => {
          const hit = result?.getText();
          if (hit && current()) onDecoded(hit, generation);
        });
        if (!current()) { controls.stop(); return; }
        controlsRef.current = { stop: () => controls.stop() };
      }
    } catch {
      if (!current()) return;
      stop();
      toast.error("Could not access the camera.");
    }
  };

  // Tear down the camera if unmounted mid-scan.
  useEffect(() => () => stop(), []);

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (o) void start();
        else stop();
      }}
    >
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="outline" type="button">
            <QrCode /> Scan QR
          </Button>
        )}
      </DialogTrigger>
      <DialogContent onCloseAutoFocus={onManual ? (e) => { e.preventDefault(); onManual(); } : undefined}>
        <DialogHeader>
          <DialogTitle>Scan a connection QR</DialogTitle>
          <DialogDescription>
            Point your camera at the QR code shown on the other family’s Connections screen.
          </DialogDescription>
        </DialogHeader>
        <div className="overflow-hidden rounded-xl border bg-black">
          {/* Live camera preview — no audio/spoken content to caption; an empty captions track
              satisfies the a11y "video needs captions" rule for a decorative live feed. */}
          <video
            ref={videoRef}
            className="aspect-square w-full object-cover"
            muted
            playsInline
            aria-label="Camera preview for scanning a QR code"
          >
            <track kind="captions" />
          </video>
        </div>
        <p className="text-sm text-muted-foreground">{CONNECTION_COPY.scanAlternative}</p>
        <Button type="button" variant="outline" onClick={() => { stop(); setOpen(false); }}>Type or paste code</Button>
        {!scanning && (
          <p className="text-center text-sm text-muted-foreground">Starting camera…</p>
        )}
      </DialogContent>
    </Dialog>
  );
}
