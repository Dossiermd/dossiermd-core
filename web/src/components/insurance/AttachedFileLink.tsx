import { Paperclip } from "lucide-react";
import { Link } from "react-router-dom";
import { cn } from "@/lib/utils";

/**
 * "Attached file": opens the file a claim or expense was filed with (a forwarded email or
 * its attachment) at `/documents/<id>`. The ONE definition: the Insurance page's claim and expense
 * rows and the offline viewer's Insurance section both render it.
 *
 * The viewer imports this file by source, so it stays pure: no `lib/api`, `lib/prefs`,
 * `providers/`, TanStack Query or toasts, or the viewer build's module firewall fails.
 *
 * Whether to show it is the caller's decision; the viewer shows it only when the archive carries
 * the document. Opening a file is a read, so it is never write-gated: a view-only member can open
 * it too. By default it sits inline, as one item of a row's metadata line; a caller's `className`
 * places it elsewhere, and its display class replaces the inline one.
 */
export function AttachedFileLink({ documentId, className }: { documentId: string; className?: string }) {
  return (
    <Link
      to={`/documents/${documentId}`}
      aria-label="Open attached file"
      className={cn("inline-flex items-center gap-1 font-medium text-primary hover:underline", className)}
    >
      <Paperclip className="size-3.5" aria-hidden /> Attached file
    </Link>
  );
}
