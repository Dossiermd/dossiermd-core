import { useFormatPreferences } from "@/lib/formatPreferences";
/**
 * Care team — who looks after whom, and what for.
 *
 * The one derivation an archive can do that a card alone can't: a provider's `record_ids` are
 * resolved to the records' own titles, so "3 linked records" becomes "Asthma, Eczema" — the
 * answer to "why is this person in my care team?" without opening anything.
 */
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { formatDate } from "@/lib/utils";
import { Card } from "@dossiermd/shared/ui/card";
import { Stethoscope } from "lucide-react";
import { PageHeader } from "~/components/PageHeader";
import { SectionEmpty } from "~/components/SectionEmpty";
import type { DatasetRows } from "~/data/datasets";
import { useMemberRows } from "~/data/hooks";
import { useMemberScope } from "~/data/scope";

type ProviderRow = DatasetRows["care_providers"];

export function CareTeam() {
  const { memberId, members } = useMemberScope();
  const { rows, status } = useMemberRows("care_providers", memberId);
  const { rows: records } = useMemberRows("records", memberId);
  const showMember = memberId == null && members.length > 1;
  // A provider can be family-wide (no `member_id`), so the lookup takes the nullable field.
  const name = (id: string | null | undefined) =>
    members.find((m) => m.id === id)?.display_name ?? "Everyone";

  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader
        title="Care team"
        subtitle="The clinicians and practices recorded in this archive, and what each is linked to."
      />
      {rows.length === 0 ? (
        <SectionEmpty
          status={status}
          icon={<Stethoscope />}
          loading="Loading the care team…"
          title="No care team in this archive"
          description="Providers recorded in the app appear here with their contact details and linked records."
        />
      ) : (
        <div className="space-y-3">
          {[...rows]
            .sort((a, b) => a.name.localeCompare(b.name))
            .map((provider) => (
              <ProviderCard
                key={provider.id}
                provider={provider}
                records={records}
                who={showMember ? name(provider.member_id) : null}
              />
            ))}
        </div>
      )}
    </div>
  );
}

function ProviderCard({
  provider,
  records,
  who,
}: {
  provider: ProviderRow;
  records: DatasetRows["records"][];
  who: string | null;
}) {
  useFormatPreferences();
  const linked = (provider.record_ids ?? [])
    .map((id) => records.find((r) => r.id === id)?.title)
    .filter((title): title is string => !!title);
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {/* The app's provider avatar: titles never become initials; the colour seed is
            the full name. Decorative, because the name is written beside it. */}
        <GeneratedAvatar name={provider.name} provider className="size-9 text-xs" decorative />
        <span className="font-semibold">{provider.name}</span>
        {provider.specialty && (
          <span className="text-sm text-muted-foreground">{provider.specialty}</span>
        )}
        {provider.roles?.includes("emergency_contact") && (
          <span className="rounded-full border px-2 py-0.5 text-xs font-medium">Emergency contact</span>
        )}
        {who && <span className="text-xs text-muted-foreground">{who}</span>}
      </div>
      <dl className="mt-2 grid gap-x-6 gap-y-1 sm:grid-cols-2">
        {provider.contact_relationship && (
          <Line label="Relationship" value={provider.contact_relationship} />
        )}
        {provider.phone && <Line label="Phone" value={provider.phone} />}
        {provider.email && <Line label="Email" value={provider.email} />}
        {provider.address && <Line label="Address" value={provider.address} />}
        {provider.created_at && (
          <Line label="Added" value={formatDate(provider.created_at)} />
        )}
      </dl>
      {linked.length > 0 && (
        <p className="mt-2 text-sm text-muted-foreground">
          Linked to: {linked.join(", ")}
        </p>
      )}
      {provider.notes && <p className="mt-1 text-sm text-muted-foreground">{provider.notes}</p>}
    </Card>
  );
}

function Line({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate font-medium">{value}</dd>
    </div>
  );
}
