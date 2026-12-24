import { Link } from "react-router-dom";

/**
 * "From <document>": opens the document a reading was read from. The ONE definition: the app's
 * reading rows (`ReadingDocument`) and the offline viewer's readings table both render it.
 *
 * The viewer imports this file by source, so it stays pure: no `lib/api`, `lib/prefs`,
 * `providers/`, TanStack Query or toasts, or the viewer build's module firewall fails.
 */
export function ReadingDocumentLink({ documentId, name }: { documentId: string; name: string | null }) {
  return (
    <Link
      to={`/documents/${documentId}`}
      className="break-words font-medium text-primary hover:underline"
    >
      {name ? `From ${name}` : "From a document"}
    </Link>
  );
}
