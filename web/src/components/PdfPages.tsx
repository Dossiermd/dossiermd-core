import { useEffect, useRef, useState } from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { LoadingScreen } from "@/components/ui/feedback";

/** A PDF's pages as pictures, each painted when it comes near the screen. `onFail` is told once
 *  when the file can't be shown. */
export function PdfPages({ title, file, onFail }: { title: string; file: Blob; onFail: () => void }) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const failRef = useRef(onFail);
  failRef.current = onFail;

  useEffect(() => {
    let ended = false;
    let close: (() => void) | undefined;
    setPdf(null);
    import("@/lib/pdfPages").then(({ openPdf }) => openPdf(file)).then(
      (opened) => {
        if (ended) return opened.close();
        close = opened.close;
        setPdf(opened.pdf);
      },
      () => { if (!ended) failRef.current(); },
    );
    return () => { ended = true; close?.(); };
  }, [file]);

  if (!pdf) return <LoadingScreen label="Opening…" />;
  return (
    <div role="group" aria-label={title} tabIndex={0} className="min-h-0 flex-1 space-y-3 overflow-y-auto rounded-md border bg-muted p-3">
      {Array.from({ length: pdf.numPages }, (_, i) => (
        <PdfPage key={i} pdf={pdf} number={i + 1} />
      ))}
    </div>
  );
}

function PdfPage({ pdf, number }: { pdf: PDFDocumentProxy; number: number }) {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(false);
  const [ratio, setRatio] = useState(1 / Math.SQRT2); // A4 until the page says otherwise
  const [text, setText] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => setNear(entry.isIntersecting), { rootMargin: "100% 0px" });
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (!near) return;
    let ended = false;
    let stop: (() => void) | undefined;
    const target = canvas.current!;
    (async () => {
      const { MAX_PIXELS } = await import("@/lib/pdfPages");
      const page = await pdf.getPage(number);
      if (ended) return;
      const natural = page.getViewport({ scale: 1 });
      setRatio(natural.width / natural.height);
      const wanted = (box.current!.clientWidth * window.devicePixelRatio) / natural.width;
      const most = Math.sqrt(MAX_PIXELS / (natural.width * natural.height));
      const viewport = page.getViewport({ scale: Math.min(wanted, most) });
      target.width = Math.max(1, Math.floor(viewport.width));
      target.height = Math.max(1, Math.floor(viewport.height));
      const painting = page.render({ canvas: target, viewport });
      stop = () => painting.cancel();
      await painting.promise;
      const words = await page.getTextContent();
      if (!ended) setText(words.items.map((item) => ("str" in item ? item.str + (item.hasEOL ? "\n" : "") : "")).join(""));
    })().catch(() => { if (!ended) setFailed(true); });
    return () => {
      ended = true;
      stop?.();
      target.width = target.height = 0; // a long file must not keep every page's pixels
    };
  }, [near, pdf, number]);

  const label = `Page ${number} of ${pdf.numPages}`;
  return (
    <div ref={box} style={{ aspectRatio: ratio }} className="relative mx-auto w-full max-w-4xl bg-white shadow-sm">
      <canvas ref={canvas} role="img" aria-label={label} className="size-full" />
      <p className="sr-only">{text}</p>
      {failed && <p className="absolute inset-x-0 top-3 text-center text-sm text-black">{label} can’t be shown here.</p>}
    </div>
  );
}
