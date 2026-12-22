import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Target } from "lucide-react";
import { useState } from "react";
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
import { FormError } from "@/components/ui/form-error";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/label";
import { api } from "@/lib/api";
import type { WorkoutGoal } from "@/lib/types";

/** Set a person's WEEKLY training targets (WHO: 150 active minutes). */
export function ExerciseGoalDialog({
  familyId,
  memberId,
  goal,
}: {
  familyId: string;
  memberId: string;
  goal: WorkoutGoal;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [sessions, setSessions] = useState(goal.weekly_sessions_target);
  const [minutes, setMinutes] = useState(goal.weekly_active_minutes_target);
  const [maxHr, setMaxHr] = useState(goal.max_hr_override?.toString() ?? "");
  const [restingHr, setRestingHr] = useState(goal.resting_hr?.toString() ?? "");
  const numOrNull = (s: string) => (s.trim() === "" ? null : Number(s));

  const save = useMutation({
    mutationFn: () =>
      api.setWorkoutGoal(familyId, memberId, {
        weekly_sessions_target: sessions,
        weekly_active_minutes_target: minutes,
        weekly_sets_target: goal.weekly_sets_target,
        weekly_distance_m_target: goal.weekly_distance_m_target,
        max_hr_override: numOrNull(maxHr),
        resting_hr: numOrNull(restingHr),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["workout-goal", familyId, memberId] });
      toast.success("Goal updated");
      setOpen(false);
    },
  });

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!save.isPending) { setOpen(o); save.reset(); } }}>
      <DialogTrigger asChild>
        <Button variant="outline">
          <Target /> Goal
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Weekly training goal</DialogTitle>
          <DialogDescription>
            The WHO recommends at least 150 active minutes a week. Set what works for you.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <Field label="Workouts per week" htmlFor="eg-sessions">
            <Input
              id="eg-sessions"
              type="number"
              min="0"
              max="21"
              value={sessions}
              onChange={(e) => setSessions(Number(e.target.value))}
            />
          </Field>
          <Field label="Active minutes per week" htmlFor="eg-minutes">
            <Input
              id="eg-minutes"
              type="number"
              min="0"
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
            />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field
              label="Max heart rate"
              htmlFor="eg-maxhr"
              hint="Optional — else 220−age is used for zones."
            >
              <Input
                id="eg-maxhr"
                type="number"
                min="100"
                max="230"
                placeholder="bpm"
                value={maxHr}
                onChange={(e) => setMaxHr(e.target.value)}
              />
            </Field>
            <Field label="Resting heart rate" htmlFor="eg-resthr" hint="Optional — enables Karvonen zones.">
              <Input
                id="eg-resthr"
                type="number"
                min="30"
                max="120"
                placeholder="bpm"
                value={restingHr}
                onChange={(e) => setRestingHr(e.target.value)}
              />
            </Field>
          </div>
        </div>
        <FormError message={save.isError ? "Could not save the goal. Try again." : null} />
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" disabled={save.isPending} onClick={() => { setOpen(false); save.reset(); }}>
            Cancel
          </Button>
          <Button disabled={save.isPending} onClick={() => save.mutate()}>
            Save
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
