import { GOAL_COPY, type GoalId } from "@/lib/onboardingGoals";

/** The wizard's goal question: tick any of the offered goals (or none) and continue. */
export function GoalGate({
  available,
  selected,
  onChange,
}: {
  available: GoalId[];
  selected: GoalId[];
  onChange: (next: GoalId[]) => void;
}) {
  const toggle = (id: GoalId) =>
    onChange(selected.includes(id) ? selected.filter((g) => g !== id) : [...selected, id]);
  return (
    <fieldset className="space-y-2">
      <legend className="mb-2 font-serif text-base font-medium">
        What do you want to use DossierMD for?
      </legend>
      <p className="text-sm text-muted-foreground">
        Pick any that fit, or none. We'll suggest a few extra steps to match.
      </p>
      {available.map((id) => (
        <label
          key={id}
          className="flex cursor-pointer items-start gap-3 rounded-lg border bg-card p-3 text-left"
        >
          <input
            type="checkbox"
            className="mt-1"
            checked={selected.includes(id)}
            onChange={() => toggle(id)}
          />
          <span>
            <span className="block text-sm font-medium">{GOAL_COPY[id].title}</span>
            <span className="block text-xs text-muted-foreground">{GOAL_COPY[id].blurb}</span>
          </span>
        </label>
      ))}
    </fieldset>
  );
}
