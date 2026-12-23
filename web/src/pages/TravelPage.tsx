import { useFormWrite } from "@/lib/useFormWrite";
import { FormWriteError } from "@/components/FormWriteError";
import { createDuplicateReview, RegimenDuplicateReview, regimenConflictMessage, SavedRegimenLink } from "@/components/RegimenDuplicateReview";
import { sessionEpoch, LOCAL_PHI_CLEARED_EVENT } from "@/lib/api";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Info, Pill, Plane, Syringe } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { toast } from "sonner";
import { PollReadError } from "@/components/PollReadError";
import { MemberFilterChips } from "@/components/MemberChip";
import { PageHeader } from "@/components/PageHeader";
import { WriteGate } from "@/components/WriteGate";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { LoadingScreen } from "@/components/ui/feedback";
import { Select } from "@/components/ui/input";
import { DividedList, SectionCard } from "@/components/ui/section";
import { api } from "@/lib/api";
import { useMemberRoute } from "@/lib/memberRoute";
import { currentRead, readState, sectionReadError } from "@/lib/readState";
import { sendRegimen } from "@/lib/regimenCreation";
import type { TravelVaccine } from "@/lib/types";
import { today } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";

const REQUIREMENT_LABEL: Record<TravelVaccine["requirement"], string> = {
  required: "Required",
  recommended: "Recommended",
  routine: "Routine — keep up to date",
};
const REQUIREMENT_ORDER: TravelVaccine["requirement"][] = ["required", "recommended", "routine"];

export function TravelPage() {
  const { activeUnit } = useUnit();
  const { user } = useAuth();
  const qc = useQueryClient();
  const familyId = activeUnit?.id;

  const members = useQuery({
    queryKey: ["members", familyId],
    queryFn: () => api.listMembers(familyId!),
    enabled: !!familyId,
  });
  const selfId =
    members.data?.find((m) => m.user_id === user?.id)?.id ?? members.data?.[0]?.id ?? "";
  const { activeMember, setMember } = useMemberRoute({ basePath: "/travel", selfId });

  const catalog = useQuery({
    queryKey: ["travel-catalog", familyId],
    queryFn: () => api.getTravelCatalog(familyId!),
    enabled: !!familyId,
  });
  const imms = useQuery({
    queryKey: ["immunizations", familyId, activeMember],
    queryFn: () => api.listImmunizations(familyId!, activeMember),
    enabled: !!familyId && !!activeMember,
  });

  const [destKey, setDestKey] = useState<string>("");
  const destinations = catalog.data?.destinations ?? [];
  const dest = destinations.find((d) => d.key === destKey) ?? destinations[0];
  // Until this person's record has been READ, no vaccine is known to be unrecorded: a failed
  // or in-flight read listed every one with a live Record button, and a tap filed a second dose
  // dated today. While the read is in flight the rows wait; a failed read keeps the requirements
  // readable but offers no Record until a retry lands. Twin of Android `TravelScreen`.
  const recordedCodes = new Set((imms.data ?? []).map((i) => i.vaccine_code));
  const recordsPending = !!activeMember && imms.isPending;
  const peopleFailed = !activeMember && members.isError;
  const catalogRead = readState(catalog);


  // "Added" receipts, one per person + destination + medication: nothing on this page reads
  // supplements, so after a landed add the button stayed live and a second tap filed a second
  // medication. Each receipt names its person, so it survives a person or destination switch;
  // only a household switch clears them. Twin of Android TravelScreen.kt `addedProphylaxis`
  // (`remember(fid)`) ↔ iOS TravelScreen.swift `addedProphylaxis`.
  const [added, setAdded] = useState<ReadonlySet<string>>(new Set());
  const [addedFamily, setAddedFamily] = useState(familyId);
  if (addedFamily !== familyId) {
    setAddedFamily(familyId);
    setAdded(new Set());
  }
  const addedTarget = (member: string, destination: string, name: string) =>
    `${member}:${destination}:${name}`;

  const [vaccineTargets, setVaccineTargets] = useState<Record<string, { member: string; destination: string; vaccine: TravelVaccine }>>({});
  const vaccineOwner = `${sessionEpoch()}|${user?.id}|${familyId}`;
  useEffect(() => { setVaccineTargets({}); }, [vaccineOwner]);
  useEffect(() => {
    const clear = () => setVaccineTargets({});
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
  }, []);
  const currentTargets = Object.fromEntries(REQUIREMENT_ORDER.flatMap((req) =>
    (dest?.vaccines ?? []).filter((v) => v.requirement === req)).map((vaccine) =>
      [`${activeMember}:${dest?.key}:${vaccine.code}`, { member: activeMember, destination: dest?.name ?? "", vaccine }]));
  // Keep mounted owners after catalogue/list refresh; only a verified receipt retires an attempt.
  const targets = { ...vaccineTargets, ...currentTargets };

  const medicationErrorId = useId();
  const addMedication = useFormWrite<{ payload: Parameters<typeof api.addSupplement>[1]; destKey: string }, Awaited<ReturnType<typeof api.addSupplement>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId: familyId ?? "", subjectId: "", endpoint: "supplements" },
    send: async ({ owner, body, key }) => ({ outcome: "confirmed", result: await sendRegimen(body.payload, (payload) => api.addSupplement(owner.familyId, payload, { idempotencyKey: key })) }),
    failureMessage: regimenConflictMessage,
    onAcknowledged: (_ack, snapshot) => {
      const v = snapshot.body;
      setAdded((prev) => new Set(prev).add(addedTarget(v.payload.member_id!, v.destKey, v.payload.name!)));
      void qc.invalidateQueries({ queryKey: ["supplements", snapshot.owner.familyId] });
      toast.success("Added to medications");
    },
  });
  const duplicate = createDuplicateReview(addMedication, (b) => b.payload, (b, payload) => ({ ...b, payload }));
  function submitMedication(v: { name: string; member: string; destKey: string; destName: string }) {
    const body = { destKey: v.destKey, payload: { member_id: v.member, kind: "medication" as const,
      name: v.name, frequency: "daily" as const, started_on: today(), notes: "Travel prophylaxis — " + v.destName } };
    addMedication.correct(body); void addMedication.submit(body);
  }

  if (!activeUnit) return <LoadingScreen />;

  return (
    <div className=" space-y-4">
      <PageHeader title="Travel health" />
      <div aria-describedby={medicationErrorId}>
        {!duplicate.review && <FormWriteError id={medicationErrorId} write={addMedication} onRetry={addMedication.retry} onStartNewAfterReview={addMedication.startNewAfterReview} />}
        <SavedRegimenLink failure={addMedication.failure} kind="medication" />
      </div>
      <RegimenDuplicateReview familyId={activeUnit.id} review={duplicate.review}
        onConfirm={duplicate.confirm} onBack={addMedication.clear} onLeave={addMedication.clear} />

      <MemberFilterChips
        familyId={activeUnit.id}
        members={members.data ?? []}
        value={activeMember}
        onChange={setMember}
      />

      {peopleFailed && (
        <PollReadError
          message={sectionReadError("the people in this household")}
          onRetry={() => void members.refetch()}
          checking={false}
        />
      )}

      <SectionCard>
        <label className="flex items-center gap-2 text-sm">
          <Plane className="size-4 text-muted-foreground" />
          <span className="font-medium">Where are you going?</span>
          <Select
            className="w-auto"
            value={dest?.key ?? ""}
            onChange={(e) => setDestKey(e.target.value)}
            aria-label="Destination"
          >
            {destinations.map((d) => (
              <option key={d.key} value={d.key}>
                {d.name}
              </option>
            ))}
          </Select>
        </label>
      </SectionCard>

      {catalog.data?.disclaimer && (
        <div className="flex items-start gap-2 rounded-2xl border border-ochre/30 bg-ochre-tint px-4 py-3 text-[12.5px] text-ochre">
          <Info className="mt-0.5 size-4 shrink-0" />
          <p>{catalog.data.disclaimer}</p>
        </div>
      )}

      {dest && (
        <>
          <SectionCard label="Vaccines">
            {imms.isError ? (
              <PollReadError
                message="Couldn't check which vaccines are already recorded. Nothing has been lost."
                onRetry={() => void imms.refetch()}
                checking={false}
              />
            ) : recordsPending ? (
              <p className="text-sm text-muted-foreground">
                Checking which vaccines are already recorded…
              </p>
            ) : null}
            {
              <DividedList>
                {Object.entries(targets).map(([target, row]) => (
                  <TravelVaccineRow key={target} familyId={activeUnit.id} memberId={row.member}
                    destination={row.destination} vaccine={row.vaccine}
                    visible={target in currentTargets} recorded={row.member === activeMember && recordedCodes.has(row.vaccine.code)}
                    canRecord={currentRead(imms).state === "known" && !!activeMember}
                    onStart={() => setVaccineTargets((rows) => ({ ...rows, [target]: row }))} />
                ))}
              </DividedList>
            }
          </SectionCard>

          {dest.medications.length > 0 && (
            <SectionCard label="Prophylactic medications">
              <DividedList>
                {dest.medications.map((m) => (
                  <div key={m.name} className="flex items-center gap-3 py-3">
                    <span className="grid size-10 shrink-0 place-items-center rounded-full bg-accent text-primary [&_svg]:size-5">
                      <Pill />
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold">{m.name}</p>
                      {m.note && <p className="text-[12px] text-muted-foreground">{m.note}</p>}
                    </div>
                    {added.has(addedTarget(activeMember, dest.key, m.name)) ? (
                      <span className="flex shrink-0 items-center gap-1 rounded-full bg-sage-tint px-3 py-1 text-[11px] font-semibold text-sage">
                        <Check className="size-3.5" /> Added
                      </span>
                    ) : (
                      <WriteGate>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            submitMedication({
                              name: m.name,
                              member: activeMember,
                              destKey: dest.key,
                              destName: dest.name,
                            })
                          }
                          disabled={addMedication.editsLocked || !activeMember}
                        >
                          Add medication
                        </Button>
                      </WriteGate>
                    )}
                  </div>
                ))}
              </DividedList>
              <p className="mt-2 text-[12px] text-muted-foreground">
                Adds an ongoing medication you can edit (dose, start/end) on the Medications page —
                your travel clinic decides the right one and timing.
              </p>
            </SectionCard>
          )}

          {dest.advice.length > 0 && (
            <SectionCard label="Before & during your trip">
              <ul className="space-y-1.5 text-sm text-muted-foreground">
                {dest.advice.map((a, i) => (
                  <li key={i} className="flex gap-2">
                    <span className="mt-2 size-1.5 shrink-0 rounded-full bg-primary/60" />
                    {a}
                  </li>
                ))}
              </ul>
            </SectionCard>
          )}
        </>
      )}

      {/* "No destinations available" only from a catalogue read that landed. */}
      {catalogRead.state === "unavailable" && (
        <PollReadError
          message={sectionReadError("travel destinations")}
          onRetry={() => void catalog.refetch()}
          checking={false}
        />
      )}
      {!dest && catalogRead.state === "known" && (
        <SectionCard>
          <Badge variant="secondary">No destinations available</Badge>
        </SectionCard>
      )}
    </div>
  );
}

/** One mounted writer per person/destination/vaccine, with a frozen date and note. */
function TravelVaccineRow({ familyId, memberId, destination, vaccine: v, visible, recorded, canRecord, onStart }: {
  familyId: string; memberId: string; destination: string; vaccine: TravelVaccine; visible: boolean; recorded: boolean; canRecord: boolean; onStart: () => void;
}) {
  const { user } = useAuth(); const qc = useQueryClient(); const errorId = useId();
  const write = useFormWrite<Parameters<typeof api.createImmunization>[1], Awaited<ReturnType<typeof api.createImmunization>>>({
    owner: { epoch: sessionEpoch(), userId: user?.id ?? "", familyId, subjectId: memberId, endpoint: "immunizations" },
    send: async (snapshot) => ({ outcome: "confirmed", result: await api.createImmunization(snapshot.owner.familyId, snapshot.body, { idempotencyKey: snapshot.key }) }),
    onAcknowledged: () => { toast.success("Vaccine recorded"); return qc.invalidateQueries({ queryKey: ["immunizations", familyId, memberId] }); },
  });
  return <div hidden={!visible} aria-describedby={errorId}>
    <div className="flex items-center gap-3 py-3">
      <span className="grid size-10 shrink-0 place-items-center rounded-full bg-accent text-primary [&_svg]:size-5"><Syringe /></span>
      <div className="min-w-0 flex-1"><p className="text-sm font-semibold">{v.name}</p>
        <p className="text-[12px] text-muted-foreground">{REQUIREMENT_LABEL[v.requirement]}{v.note ? ` · ${v.note}` : ""}</p></div>
      {recorded && canRecord && !write.snapshot ?
        <span className="flex shrink-0 items-center gap-1 rounded-full bg-sage-tint px-3 py-1 text-[11px] font-semibold text-sage"><Check className="size-3.5" /> Recorded</span> :
        canRecord ? <WriteGate><Button variant="outline" size="sm" disabled={write.editsLocked || write.phase === "confirmed"} onClick={() => {
          onStart(); const body = { member_id: memberId, vaccine_code: v.code, given_on: today(), notes: `${v.name} — travel: ${destination}` };
          write.correct(body); void write.submit(body);
        }}>Record</Button></WriteGate> : null}
    </div>
    <FormWriteError id={errorId} nothingToCorrect write={write} onRetry={write.retry} onStartNewAfterReview={write.startNewAfterReview} />
  </div>;
}
