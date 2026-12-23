import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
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
import { BirthDateField } from "@/components/BirthDateField";
import { FormError } from "@/components/ui/form-error";
import { Input, Select } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ApiError, api } from "@/lib/api";
import { deceasedMinFor, lifeDatesProblem } from "@/lib/lifeDates";
import type { BiologicalSex, Member } from "@/lib/types";
import { today } from "@/lib/utils";
import { outcomeUnknown } from "@/lib/writeOutcome";

const birthOf = (m: Member) => ({
  birth_date: m.birth_date || null,
  birth_year: m.birth_year || null,
});
const deathOf = (m: Member) => ({
  is_deceased: !!m.is_deceased,
  deceased_on: (m.is_deceased && m.deceased_on) || null,
  deceased_on_approximate: !!(m.is_deceased && m.deceased_on && m.deceased_on_approximate),
});
const same = (a: object, b: object) => JSON.stringify(a) === JSON.stringify(b);

/**
 * Edit a person's basic profile details (name, sex at birth, birth year, deceased) via
 * PATCH /members/{id}. The one shared editor — used from the person page header so a profile
 * is never stuck on "No details yet" with no way to fill it in.
 */
export function EditDetailsDialog({
  familyId,
  member,
  trigger,
  open: controlledOpen,
  onOpenChange,
}: {
  familyId: string;
  member: Member;
  trigger?: ReactNode;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const qc = useQueryClient();
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = controlledOpen ?? uncontrolledOpen;
  const setOpen = (next: boolean) => {
    if (controlledOpen !== undefined) onOpenChange?.(next);
    else setUncontrolledOpen(next);
  };
  // The person as they were when the dialog opened: only what the user changed since is sent, so
  // impossible dates stored long ago never block a rename.
  const [opened, setOpened] = useState(member);
  // Groups sent in a save whose answer was lost. They may be stored, so they are sent again even
  // when the person has since typed the old value back.
  const [unconfirmed, setUnconfirmed] = useState<string[]>([]);
  const [name, setName] = useState(member.display_name);
  const [sex, setSex] = useState<BiologicalSex | "">(member.sex ?? "");
  const [birthYear, setBirthYear] = useState(member.birth_year ? String(member.birth_year) : "");
  const [birthDate, setBirthDate] = useState(member.birth_date ?? "");
  const [deceased, setDeceased] = useState(!!member.is_deceased);
  const [deceasedOn, setDeceasedOn] = useState(member.deceased_on ?? "");
  const [deceasedApprox, setDeceasedApprox] = useState(!!member.deceased_on_approximate);
  const [bloodType, setBloodType] = useState(member.blood_type ?? "");
  // Cause of death — captured inline when a living person is newly marked deceased, and
  // stored server-side as a (by default hereditary) condition record. Only sent on that
  // transition (not deceased at open).
  const [cause, setCause] = useState("");
  const [causeHereditary, setCauseHereditary] = useState(true);
  const marksNewlyDeceased = !opened.is_deceased && deceased;
  // "Unknown" birth is for people WITHOUT a login: any row with a login is someone's
  // own row, and they know when they were born. A managed person with no birth on record opens
  // on Unknown, so saving never has to invent one. (BirthDateField remounts on every open.)
  const allowUnknownBirth = !member.user_id;
  // Each group goes whole: its fields only make sense together.
  const birth = { birth_date: birthDate || null, birth_year: birthYear ? Number(birthYear) : null };
  const death = {
    is_deceased: deceased,
    deceased_on: deceased && deceasedOn ? deceasedOn : null,
    deceased_on_approximate: deceased && !!deceasedOn && deceasedApprox,
  };
  const birthChanged = unconfirmed.includes("birth") || !same(birth, birthOf(opened));
  const deathChanged = unconfirmed.includes("death") || !same(death, deathOf(opened));
  const changed = [
    ...(unconfirmed.includes("name") || name.trim() !== opened.display_name ? ["name"] : []),
    ...(unconfirmed.includes("sex") || sex !== (opened.sex ?? "") ? ["sex"] : []),
    ...(birthChanged ? ["birth"] : []),
    ...(deathChanged ? ["death"] : []),
    ...(unconfirmed.includes("blood") || bloodType !== (opened.blood_type ?? "") ? ["blood"] : []),
  ];
  // Say what's impossible before Save — the server refuses the same dates (a 422), and like it
  // only when one of them is changed; this is the assist, not the guard.
  const datesProblem = lifeDatesProblem({
    birthDate,
    birthYear,
    deceased,
    deceasedOn,
    deceasedApproximate: deceasedApprox,
    today: today(),
  });
  const problem = birthChanged || deathChanged ? datesProblem : null;
  const deceasedMin = deceasedMinFor({ birthDate, birthYear, deceasedApproximate: deceasedApprox });

  function reset() {
    setOpened(member);
    setUnconfirmed([]);
    setName(member.display_name);
    setSex(member.sex ?? "");
    setBirthYear(member.birth_year ? String(member.birth_year) : "");
    setBirthDate(member.birth_date ?? "");
    setDeceased(!!member.is_deceased);
    setDeceasedOn(member.deceased_on ?? "");
    setDeceasedApprox(!!member.deceased_on_approximate);
    setBloodType(member.blood_type ?? "");
    setCause("");
    setCauseHereditary(true);
  }

  const mutation = useMutation({
    mutationFn: () =>
      api.updateMember(familyId, member.id, {
        ...(changed.includes("name") ? { display_name: name.trim() } : {}),
        ...(changed.includes("sex") ? { sex: sex || null } : {}),
        ...(birthChanged ? birth : {}),
        ...(deathChanged ? death : {}),
        ...(changed.includes("blood") ? { blood_type: bloodType || null } : {}),
        // Record the cause of death (as a condition) only on the transition to deceased.
        ...(marksNewlyDeceased && cause.trim()
          ? { cause_of_death: cause.trim(), cause_of_death_hereditary: causeHereditary }
          : {}),
      }),
    onSuccess: (updated: Member) => {
      qc.setQueryData<Member[]>(["members", familyId], (old) =>
        old?.map((m) => (m.id === updated.id ? updated : m)),
      );
      qc.setQueryData(["member", familyId, member.id], updated);
      qc.invalidateQueries({ queryKey: ["members", familyId] });
      qc.invalidateQueries({ queryKey: ["tree", familyId] });
      // The summary withholds the adult blood pressure category by age.
      qc.invalidateQueries({ queryKey: ["measurements", familyId] });
      // Name/sex/birth/deceased/blood-type also show on the cross-family merged tree.
      qc.invalidateQueries({ queryKey: ["connected-tree", familyId] });
      // A cause-of-death condition record may have been created — refresh records views.
      if (marksNewlyDeceased && cause.trim())
        qc.invalidateQueries({ queryKey: ["records", familyId] });
      toast.success("Details updated");
      setOpen(false);
    },
    onError: (err) => {
      if (outcomeUnknown(err)) setUnconfirmed(changed);
      toast.error(err instanceof ApiError ? err.message : "Could not save these details.");
    },
  });

  useEffect(() => {
    if (controlledOpen) reset();
  }, [controlledOpen]);

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        setOpen(o);
        if (o) reset();
      }}
    >
      {controlledOpen === undefined && (
        <DialogTrigger asChild>
          {trigger ?? (
            <Button variant="outline" size="sm">
              <Pencil /> Edit details
            </Button>
          )}
        </DialogTrigger>
      )}
      <DialogContent>
        <form
          // The pickers' own min/max would also refuse impossible dates nobody touched.
          noValidate={!!datesProblem && !problem}
          onSubmit={(e) => {
            e.preventDefault();
            mutation.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>Edit details</DialogTitle>
            <DialogDescription>Basic profile information for {member.display_name}.</DialogDescription>
          </DialogHeader>
          <div className="mt-4 space-y-4">
            <Field label="Name" htmlFor="ed-name">
              <Input id="ed-name" required value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field label="Sex at birth" htmlFor="ed-sex" hint="Used for hereditary risk where relevant.">
              <Select id="ed-sex" value={sex} onChange={(e) => setSex(e.target.value as BiologicalSex)}>
                <option value="">Prefer not to say</option>
                <option value="female">Female</option>
                <option value="male">Male</option>
                <option value="intersex">Intersex</option>
                <option value="unknown">Unknown</option>
              </Select>
            </Field>
            <BirthDateField
              birthDate={birthDate}
              birthYear={birthYear}
              allowUnknown={allowUnknownBirth}
              unknown={allowUnknownBirth && !member.birth_date && !member.birth_year}
              onChange={(v) => {
                setBirthDate(v.birthDate);
                setBirthYear(v.birthYear);
              }}
            />
            <Field label="Blood type" htmlFor="ed-blood" hint="Shown on the emergency (ICE) card.">
              <Select id="ed-blood" value={bloodType} onChange={(e) => setBloodType(e.target.value)}>
                <option value="">Unknown</option>
                {["O+", "O−", "A+", "A−", "B+", "B−", "AB+", "AB−"].map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </Select>
            </Field>
            <div className="flex items-center justify-between">
              <label htmlFor="ed-deceased" className="text-sm font-medium">
                Deceased
              </label>
              <Switch id="ed-deceased" checked={deceased} onCheckedChange={setDeceased} />
            </div>
            {deceased && (
              <>
                <Field label="Date of passing" htmlFor="ed-deceased-on" hint="Optional — shows a 1941–2025 lifespan on their profile. Their standing reminders are silenced.">
                  <Input
                    id="ed-deceased-on"
                    type="date"
                    min={deceasedMin}
                    max={today()}
                    value={deceasedOn}
                    onChange={(e) => setDeceasedOn(e.target.value)}
                  />
                </Field>
                {deceasedOn && (
                  <div className="-mt-1 flex items-center gap-2">
                    <Switch
                      id="ed-deceased-approx"
                      checked={deceasedApprox}
                      onCheckedChange={setDeceasedApprox}
                    />
                    <label htmlFor="ed-deceased-approx" className="text-sm text-muted-foreground">
                      Approximate date — I don't know the exact day
                    </label>
                  </div>
                )}
                {marksNewlyDeceased && (
                  <div className="space-y-3 rounded-md border bg-muted/40 p-3">
                    <Field
                      label="Cause of death"
                      htmlFor="ed-cause"
                      hint="Optional — saved as a condition on their record. One of the most valuable pieces of family history you can keep."
                    >
                      <Input
                        id="ed-cause"
                        value={cause}
                        onChange={(e) => setCause(e.target.value)}
                        placeholder="e.g. Heart attack, breast cancer, stroke"
                        maxLength={200}
                      />
                    </Field>
                    {cause.trim() && (
                      <div className="flex items-start justify-between gap-3">
                        <label htmlFor="ed-cause-hereditary" className="text-sm font-medium">
                          Runs in the family
                          <span className="mt-0.5 block text-xs font-normal text-muted-foreground">
                            Count it toward relatives' hereditary risk.
                          </span>
                        </label>
                        <Switch
                          id="ed-cause-hereditary"
                          checked={causeHereditary}
                          onCheckedChange={setCauseHereditary}
                          className="mt-0.5"
                        />
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
            {/* BirthDateField already announces a future birth year inline (it does whenever
                no exact date backs the year) — don't say it twice. */}
            <FormError
              message={
                problem && !(problem.field === "birth_year" && !birthDate) ? problem.message : null
              }
            />
          </div>
          <div className="mt-6 flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending || !!problem || !name.trim()}>
              Save
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
