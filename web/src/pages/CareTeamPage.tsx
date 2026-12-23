import { useFeatureQuery } from "@/lib/useFeatureQuery";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, MapPin, Pencil, Phone, Stethoscope, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { GeneratedAvatar } from "@/components/GeneratedAvatar";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { RecordDialog, useRecordDialog } from "@/components/RecordDialog";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { BlurredPreview, LoadingScreen, PageSkeleton } from "@/components/ui/feedback";
import { Input, Select, Textarea } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { historyWindow } from "@/lib/historyPage";
import { HistoryContinuation } from "@/components/HistoryContinuation";
import type { Schemas } from "@/lib/schema";
import type { MedicalRecord } from "@/lib/types";
import { useUnit } from "@/providers/UnitProvider";

type Provider = Schemas["CareProviderOut"];

/**
 * Care team directory — doctors, clinics, pharmacies. Name + specialty + contact
 * are Tier-1 (a specialty is a condition-class discriminator), so the specialty
 * grouping below happens client-side over the decrypted list; the server cannot
 * group or filter for us by design.
 */
export function CareTeamPage() {
  const { activeUnit } = useUnit();
  const familyId = activeUnit?.id ?? "";
  const [confirm, setConfirm] = useState<Provider | null>(null);
  const [editing, setEditing] = useState<Provider | null>(null);
  const qc = useQueryClient();

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const providersKey = ["care-providers", familyId];
  const readProviders = (page: Parameters<typeof api.listCareProviders>[2]) => api.listCareProviders(familyId, undefined, page);
  const providers = useQuery({
    queryKey: providersKey,
    queryFn: ({ signal }) => historyWindow(readProviders, signal),
    enabled: !!familyId,
  });
  // Decrypted records power the "conditions this provider treats" links.
  const records = useFeatureQuery([], {
    queryKey: ["records", familyId],
    queryFn: ({ signal }) => api.listRecords(familyId, undefined, signal),
    enabled: !!familyId,
  });
  const conditions = (records.data ?? []).filter((r) => r.record_type === "condition");
  const conditionTitle = (id: string) => conditions.find((r) => r.id === id)?.title;

  const del = useMutation({
    mutationFn: (id: string) => api.deleteCareProvider(familyId, id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["care-providers", familyId] });
      toast.success("Provider removed");
    },
    onError: () => toast.error("Could not remove provider."),
  });

  if (!activeUnit) return <LoadingScreen />;

  const all = providers.data?.items ?? [];
  // Group by specialty (client-side — Tier-1). Un-specialised entries last.
  const groups = new Map<string, Provider[]>();
  for (const p of all) {
    const key = p.specialty?.trim() || "Other";
    groups.set(key, [...(groups.get(key) ?? []), p]);
  }
  const ordered = [...groups.entries()].sort(([a], [b]) =>
    a === "Other" ? 1 : b === "Other" ? -1 : a.localeCompare(b),
  );
  const memberName = (id: string | null | undefined) =>
    members.data?.find((m) => m.id === id)?.display_name;

  return (
    <div className="">
      <PageHeader
        title="Care team"
        description="Everyone who looks after your family — doctors, clinics, pharmacies — with their contact details in one place."
        actions={
          <WriteGate>
            <ProviderDialog familyId={familyId} conditions={conditions} />
          </WriteGate>
        }
      />

      {providers.isLoading ? (
        <PageSkeleton kind="list" rows={4} />
      ) : all.length === 0 ? (
        <BlurredPreview
          icon={<Stethoscope />}
          title="No providers yet"
          description="Add your GP, specialists and pharmacy so contact details are always at hand — and shareable in an emergency."
          sample="list"
        />
      ) : (
        <div className="space-y-4">
          {ordered.map(([specialty, list]) => (
            <SectionCard key={specialty} label={specialty}>
              <DividedList>
                {list.map((p) => (
                  <div key={p.id} className="flex items-start gap-3 py-3">
                    <GeneratedAvatar name={p.name} provider className="size-9 text-xs" decorative />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold text-ink-1">{p.name}</p>
                      <div className="mt-0.5 flex flex-wrap gap-x-4 gap-y-0.5 text-xs text-muted-foreground">
                        {p.phone && (
                          <a
                            href={`tel:${p.phone}`}
                            className="inline-flex items-center gap-1 hover:text-ink-1"
                          >
                            <Phone className="size-3" aria-hidden /> {p.phone}
                          </a>
                        )}
                        {p.email && (
                          <a
                            href={`mailto:${p.email}`}
                            className="inline-flex items-center gap-1 hover:text-ink-1"
                          >
                            <Mail className="size-3" aria-hidden /> {p.email}
                          </a>
                        )}
                        {p.address && (
                          <span className="inline-flex items-center gap-1">
                            <MapPin className="size-3" aria-hidden /> {p.address}
                          </span>
                        )}
                      </div>
                      {p.member_id && memberName(p.member_id) && (
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          For {memberName(p.member_id)}
                        </p>
                      )}
                      {(p.record_ids ?? []).some((rid) => conditionTitle(rid)) && (
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          Treats{" "}
                          {(p.record_ids ?? [])
                            .map((rid) => conditionTitle(rid))
                            .filter(Boolean)
                            .join(" · ")}
                        </p>
                      )}
                      {p.notes && <p className="mt-1 text-xs text-ink-2">{p.notes}</p>}
                    </div>
                    <WriteGate block>
                      <div className="flex shrink-0 gap-1">
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Edit ${p.name}`}
                          onClick={() => setEditing(p)}
                        >
                          <Pencil />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`Remove ${p.name}`}
                          onClick={() => setConfirm(p)}
                        >
                          <Trash2 />
                        </Button>
                      </div>
                    </WriteGate>
                  </div>
                ))}
              </DividedList>
            </SectionCard>
          ))}
          <HistoryContinuation queryKey={providersKey} history={providers.data} read={readProviders} />
        </div>
      )}

      {editing && (
        <ProviderDialog
          familyId={familyId}
          conditions={conditions}
          existing={editing}
          open
          onOpenChange={(o) => !o && setEditing(null)}
        />
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this provider?"
        description={confirm ? `${confirm.name} will be removed from your care team.` : ""}
        confirmLabel="Remove"
        onConfirm={() => {
          if (confirm) del.mutate(confirm.id);
          setConfirm(null);
        }}
      />
    </div>
  );
}

function providerFields(p?: Provider) {
  return {
    name: p?.name ?? "",
    specialty: p?.specialty ?? "",
    phone: p?.phone ?? "",
    email: p?.email ?? "",
    address: p?.address ?? "",
    notes: p?.notes ?? "",
    memberId: p?.member_id ?? "",
    recordIds: p?.record_ids ?? [],
  };
}

function ProviderDialog({
  familyId,
  conditions,
  existing,
  open,
  onOpenChange,
}: {
  familyId: string;
  conditions: MedicalRecord[];
  existing?: Provider;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const [f, setF] = useState(() => providerFields(existing));
  const set = (patch: Partial<typeof f>) => setF((old) => ({ ...old, ...patch }));
  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId),
    enabled: !!familyId,
  });
  const dialog = useRecordDialog<Schemas["CareProviderCreate"], Provider>({
    familyId,
    endpoint: "care-providers",
    editing: !!existing,
    open,
    onOpenChange,
    send: async (snapshot) => ({
      outcome: "confirmed",
      result: await api.createCareProvider(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }),
    }),
    update: (body) => api.updateCareProvider(familyId, existing!.id, body),
    reset: () => setF(providerFields()),
    refresh: [["care-providers", familyId]],
    messages: {
      added: "Provider added",
      updated: "Provider updated",
      updateFailed: "Could not save this provider. Your details are still here.",
    },
  });
  const submit = () => {
    const text = (s: string) => s.trim() || (existing ? "" : null);
    dialog.save({
      member_id: f.memberId || null,
      name: f.name.trim(),
      specialty: text(f.specialty),
      phone: text(f.phone),
      email: text(f.email),
      address: text(f.address),
      notes: text(f.notes),
      record_ids: f.recordIds,
    });
  };

  return (
    <RecordDialog
      dialog={dialog}
      trigger={
        <Button>
          <Stethoscope /> Add provider
        </Button>
      }
      title={existing ? "Edit provider" : "Add a provider"}
      description="A doctor, clinic or pharmacy. Your medical data is encrypted with a key unique to your family."
      valid={f.name.trim() !== ""}
      submitLabel={existing ? "Save changes" : "Add provider"}
      onSubmit={submit}
    >
      <Field label="Name" htmlFor="cp-name">
        <Input
          id="cp-name"
          required
          value={f.name}
          onChange={(e) => set({ name: e.target.value })}
          placeholder="e.g. Dr Elena Marsh, Greenway Pharmacy"
        />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Specialty" htmlFor="cp-specialty" hint="Optional.">
          <Input
            id="cp-specialty"
            value={f.specialty}
            onChange={(e) => set({ specialty: e.target.value })}
            placeholder="e.g. General practice"
          />
        </Field>
        <Field label="Mainly for" htmlFor="cp-member" hint="Optional.">
          <Select
            id="cp-member"
            value={f.memberId}
            onChange={(e) => set({ memberId: e.target.value })}
          >
            <option value="">Whole family</option>
            {(members.data ?? []).map((m) => (
              <option key={m.id} value={m.id}>
                {m.display_name}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Phone" htmlFor="cp-phone" hint="Optional.">
          <Input
            id="cp-phone"
            type="tel"
            value={f.phone}
            onChange={(e) => set({ phone: e.target.value })}
          />
        </Field>
        <Field label="Email" htmlFor="cp-email" hint="Optional.">
          <Input
            id="cp-email"
            type="email"
            value={f.email}
            onChange={(e) => set({ email: e.target.value })}
          />
        </Field>
      </div>
      <Field label="Address" htmlFor="cp-address" hint="Optional.">
        <Input id="cp-address" value={f.address} onChange={(e) => set({ address: e.target.value })} />
      </Field>
      <Field label="Notes" htmlFor="cp-notes" hint="Optional — clinic hours, who to ask for.">
        <Textarea id="cp-notes" value={f.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
      {conditions.length > 0 && (
        <div className="space-y-1.5">
          <p id="cp-linked-conditions" className="text-sm font-medium text-ink-1">
            Linked conditions
          </p>
          <div
            role="group"
            aria-labelledby="cp-linked-conditions"
            className="max-h-40 space-y-0.5 overflow-y-auto rounded-md border border-border p-1.5"
          >
            {conditions.map((r) => (
              <label
                key={r.id}
                className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-sm hover:bg-muted"
              >
                <input
                  type="checkbox"
                  className="size-4 accent-primary"
                  checked={f.recordIds.includes(r.id)}
                  onChange={(e) =>
                      set({ recordIds: e.target.checked ? [...f.recordIds, r.id] : f.recordIds.filter((id) => id !== r.id) })
                    }
                />
                <span>
                  {r.title}
                  {members.data && members.data.length > 1 && (
                    <span className="text-muted-foreground">
                      {" "}
                      — {members.data.find((m) => m.id === r.member_id)?.display_name}
                    </span>
                  )}
                </span>
              </label>
            ))}
          </div>
          <p className="text-xs text-muted-foreground">
            Optional — the conditions this provider treats.
          </p>
        </div>
      )}
    </RecordDialog>
  );
}
