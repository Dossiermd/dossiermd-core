import { useEffect, useRef, useState } from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { Button } from "@/components/ui/button";
import { LoadingScreen } from "@/components/ui/feedback";

/** A PDF's pages as pictures, each painted when it comes near the screen. `onFail` is told once
 *  when the file can't be shown. */
export function PdfPages({ title, file, onFail }: { title: string; file: Blob; onFail: () => void }) {
  const [pdf, setPdf] = useState<PDFDocumentProxy | null>(null);
  const [box, setBox] = useState<HTMLDivElement | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const failRef = useRef(onFail);
  failRef.current = onFail;

  useEffect(() => {
    let ended = false;
    let close: (() => void) | undefined;
    setPdf(null);
    setUnavailable(false);
    import("@/lib/pdfPages").then(
      async ({ openPdf, PdfReaderUnavailable }) => {
        try {
          const opened = await openPdf(file);
          if (ended) return opened.close();
          close = opened.close;
          setPdf(opened.pdf);
        } catch (error) {
          if (ended) return;
          if (error instanceof PdfReaderUnavailable) setUnavailable(true);
          else failRef.current();
        }
      },
      () => { if (!ended) setUnavailable(true); },
    );
    return () => { ended = true; close?.(); };
  }, [file, attempt]);

  if (unavailable) {
    return (
      <div className="space-y-3">
        <p role="alert">Couldn’t load this document.</p>
        <Button variant="outline" onClick={() => setAttempt((n) => n + 1)}>Try again</Button>
      </div>
    );
  }
  if (!pdf) return <LoadingScreen label="Opening…" />;
  return (
    <div ref={setBox} role="group" aria-label={title} tabIndex={0} className="min-h-0 flex-1 space-y-3 overflow-y-auto rounded-md border bg-muted p-3">
      {box && Array.from({ length: pdf.numPages }, (_, i) => (
        <PdfPage key={i} root={box} pdf={pdf} number={i + 1} />
      ))}
    </div>
  );
}

function PdfPage({ root, pdf, number }: { root: HTMLElement; pdf: PDFDocumentProxy; number: number }) {
  const box = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(false);
  const [ratio, setRatio] = useState(1 / Math.SQRT2); // A4 until the page says otherwise
  const [text, setText] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const observer = new IntersectionObserver((entries) => setNear(entries[entries.length - 1].isIntersecting), { root, rootMargin: "100% 0px" });
    observer.observe(box.current!);
    return () => observer.disconnect();
  }, [root]);

  useEffect(() => {
    if (!near) return;
    let ended = false;
    let stop: (() => void) | undefined;
    setFailed(false);
    const target = canvas.current!;
    (async () => {
      const { MAX_PIXELS, MAX_SIDE } = await import("@/lib/pdfPages");
      const page = await pdf.getPage(number);
      if (ended) return;
      const natural = page.getViewport({ scale: 1 });
      setRatio(natural.width / natural.height);
      const wanted = (box.current!.clientWidth * window.devicePixelRatio) / natural.width;
      const most = Math.min(
        Math.sqrt(MAX_PIXELS / (natural.width * natural.height)),
        MAX_SIDE / Math.max(natural.width, natural.height),
      );
      const viewport = page.getViewport({ scale: Math.min(wanted, most) });
      target.width = Math.max(1, Math.floor(viewport.width));
      target.height = Math.max(1, Math.floor(viewport.height));
      const painting = page.render({ canvas: target, viewport });
      const free = () => page.cleanup();
      stop = () => {
        painting.cancel();
        painting.promise.then(free, free); // pdf.js keeps the page's pictures until told
      };
      await painting.promise;
      const words = await page.getTextContent().catch(() => null);
      if (!ended && words) setText(words.items.map((item) => ("str" in item ? item.str + (item.hasEOL ? "\n" : "") : "")).join(""));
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
