import { useQuery } from "@tanstack/react-query";
import { Mail } from "lucide-react";
import { type Ref, useMemo } from "react";
import { Combobox } from "@/components/ui/combobox";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { getShareRecipients } from "@/lib/shareRecipients";

/**
 * The ONE recipient-email input for share/report links — a free-text email box that also
 * suggests the user's saved care-team contacts (providers with an email) plus recently-used
 * addresses. Typing an arbitrary email still commits (free-text-first); you can also type a
 * doctor's NAME to find their address (we filter on name OR email). One concept, one component,
 * reused by ShareLinkDialog + ReportShareDialog.
 *
 * An optional inline `error` (rendered under the field, which is marked invalid and
 * described by it) and `inputRef` so a form can focus the field after its submit preflight
 * (lib/reportRecipients.ts) or a server recipient 422. Enter picks only a suggestion the
 * person arrowed to, so it never swaps the typed address for a similar one; Escape still closes the suggestions before the dialog.
 */
export function RecipientEmailField({
  familyId,
  value,
  onChange,
  id = "recipient-email",
  error,
  inputRef,
  onSuggestionsOpenChange,
}: {
  familyId: string;
  value: string;
  onChange: (v: string) => void;
  id?: string;
  error?: string | null;
  inputRef?: Ref<HTMLInputElement>;
  /** Whether the suggestions are VISIBLE, so the enclosing dialog's own Escape handler can let
   *  Escape close them first (Radix listens on the document, before the field's handler). */
  onSuggestionsOpenChange?: (open: boolean) => void;
}) {
  const errorId = `${id}-error`;
  const providers = useQuery({
    queryKey: ["care-providers", familyId],
    // The Care team page's cache entry (a collected history); suggestions use what it holds.
    queryFn: ({ signal }) => historyWindow((page) => api.listCareProviders(familyId, undefined, page), signal),
    enabled: !!familyId,
  });

  const items = useMemo(() => {
    const q = value.trim().toLowerCase();
    const provItems = (providers.data?.items ?? [])
      .filter((p) => !!p.email)
      .map((p) => ({
        label: p.email as string,
        hint: [p.name, p.specialty].filter(Boolean).join(" · "),
        name: (p.name ?? "").toLowerCase(),
      }));
    const seen = new Set(provItems.map((p) => p.label.toLowerCase()));
    const recentItems = getShareRecipients()
      .filter((e) => !seen.has(e.toLowerCase()))
      .map((e) => ({ label: e, hint: "recent", name: "" }));
    const all = [...provItems, ...recentItems];
    // Filter ourselves (filter={false}) so a typed doctor NAME surfaces their email too.
    const filtered = q
      ? all.filter((i) => i.label.toLowerCase().includes(q) || i.name.includes(q))
      : all;
    return filtered.map(({ label, hint }) => ({ label, hint }));
  }, [providers.data, value]);

  return (
    <div className="relative">
      <Mail className="pointer-events-none absolute left-2.5 top-[1.15rem] z-10 size-4 -translate-y-1/2 text-muted-foreground" />
      <Combobox
        ref={inputRef}
        id={id}
        aria-invalid={!!error}
        aria-describedby={error ? errorId : undefined}
        value={value}
        onChange={onChange}
        items={items}
        filter={false}
        highlightFirst={false}
        onOpenChange={onSuggestionsOpenChange}
        placeholder="doctor@clinic.example"
        className="pl-8"
      />
      {error && (
        <p id={errorId} className="mt-1.5 text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
