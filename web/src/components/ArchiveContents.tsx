import {
  AppWindow,
  Camera,
  FileJson,
  FileText,
  FolderOpen,
  Globe,
  Image,
  Stethoscope,
} from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * What's actually inside a portable archive, shown rather than described.
 *
 * The export page used to compress this into one sentence ("a .zip with your structured data,
 * raw files, and photos — plus an offline viewer (index.html)"), which both buried the most
 * persuasive thing the product does and leaked implementation vocabulary into the UI. The
 * archive is the promise "your record outlives us" made concrete; it deserves to be seen.
 *
 * Mirrors the real layout emitted by `app/export/portable.py` (`_build_manifest`'s `layout`),
 * row for row and in the same order — if that changes, change this in the same unit of work.
 * The `path` values below ARE that manifest's keys; only the wording is ours.
 */

const CONTENTS: { icon: ReactNode; path: string; title: string; body: string; lead?: boolean }[] = [
  {
    icon: <Globe />,
    path: "index.html",
    title: "A viewer that works forever",
    body:
      "Double-click it and your archived record opens — charts, history, documents, your family tree — in any browser, with no app, no account and no internet. It still works in twenty years.",
    lead: true,
  },
  {
    icon: <AppWindow />,
    path: "viewer/",
    title: "The viewer's own files",
    body: "The little app above, plus a copy of your data it can read. Delete the folder and everything below still works.",
  },
  {
    icon: <FileJson />,
    path: "data/",
    title: "Your records, as plain data",
    // Copy twins: Android ui/Screens.kt / ui/help/HelpContent.kt ↔ iOS Screens/DataExportScreen.swift / Help/HelpContent.swift.
    body: "One readable file per type — people, measurements, records, labs, documents and the rest. Archive contents depend on your current access. Health-history questionnaires and private journals are included only when you can access them.",
  },
  {
    icon: <FolderOpen />,
    path: "documents/",
    title: "Your original files",
    body: "Every scan, report and letter exactly as you uploaded it, filed by person.",
  },
  {
    icon: <Image />,
    path: "photos/",
    title: "Profile photos",
    body: "So the people in your record still look like themselves.",
  },
  {
    icon: <Camera />,
    path: "meal-photos/",
    title: "Photos of your meals",
    body: "The plates you photographed to estimate a meal, filed by person — so an estimated entry still shows what it was an estimate of.",
  },
  {
    icon: <Stethoscope />,
    path: "fhir/bundle.json",
    title: "A bundle for your next clinician",
    body: "Standards-based FHIR, so another system can read it without asking us for anything.",
  },
  {
    icon: <FileText />,
    path: "manifest.json",
    title: "What this archive is",
    body: "The format, the date it was made, a count of what is included, and any data omitted because of access permissions.",
  },
];

export function ArchiveContents({ className }: { className?: string }) {
  const oddTail = CONTENTS.filter((c) => !c.lead).length % 2 === 1;
  return (
    <ul className={cn("grid gap-px overflow-hidden rounded-xl bg-border sm:grid-cols-2", className)}>
      {CONTENTS.map((c, idx) => (
        <li
          key={c.path}
          className={cn(
            "flex gap-3 bg-card p-4",
            c.lead && "sm:col-span-2 bg-primary/[0.04]",
            oddTail && idx === CONTENTS.length - 1 && !c.lead && "sm:col-span-2",
          )}
        >
          <span
            className={cn(
              "mt-0.5 shrink-0 [&_svg]:size-[18px]",
              c.lead ? "text-primary" : "text-muted-foreground",
            )}
            aria-hidden="true"
          >
            {c.icon}
          </span>
          <div className="min-w-0">
            <p className="flex flex-wrap items-baseline gap-x-2 text-[14px] font-semibold leading-snug">
              {c.title}
              <code className="font-mono text-[11.5px] font-medium text-muted-foreground">
                {c.path}
              </code>
            </p>
            <p className="mt-1 text-[13px] leading-snug text-muted-foreground">{c.body}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}
