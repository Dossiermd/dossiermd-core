import { useFormatPreferences } from "@/lib/formatPreferences";
import { Search } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { Input } from "@/components/ui/input";
import {
  audienceHint,
  canStartQuestionnaire,
  filterQuestionnaires,
  groupByCategory,
  suggestedFor,
} from "@/lib/questionnaires";
import type { QuestionnaireDef } from "@/lib/types";
import { formatDate } from "@/lib/utils";

/**
 * The canonical "choose an instrument" list.
 *
 * ONE component, used by both the take-a-questionnaire flow and the standalone re-take
 * reminder dialog — they previously carried byte-identical copy-pasted markup
 *, which is exactly the drift the house rule forbids.
 *
 * It also fixes what that flat list was: sixteen identically-weighted cards, unsearchable
 * and ungrouped, with the catalog's own `category` served by the API and read by nobody, so
 * finding a depression screen meant scrolling past four alcohol screens and a prostate one
 *. Optional `person` demographics put a "Suggested for …" section on top — a
 * re-ordering, never a gate; the whole catalog stays listed underneath.
 */

/** Above this many instruments the flat list stops being scannable and earns a filter. */
const SEARCH_THRESHOLD = 6;

export function QuestionnairePicker({
  defs,
  onPick,
  takenOn,
  person,
  renderRow,
}: {
  defs: QuestionnaireDef[];
  onPick: (key: string) => void;
  /** questionnaire_key → the most recent `taken_on`, so a repeat take is obvious. */
  takenOn?: Record<string, string>;
  /** Whose assessment this is, for the suggested section. Omit to skip it entirely. */
  person?: { name: string; sex: string | null | undefined; age: number | null | undefined };
  /** Render a bespoke row (the reminder dialog shows "Reminder set · Every 3 months"). */
  renderRow?: (def: QuestionnaireDef) => ReactNode;
}) {
  const [query, setQuery] = useState("");
  const available = useMemo(() => defs.filter(canStartQuestionnaire), [defs]);
  const filtered = useMemo(() => filterQuestionnaires(available, query), [available, query]);
  const groups = useMemo(() => groupByCategory(filtered), [filtered]);
  // Suggestions follow the filter too — a search should narrow everything on screen.
  const suggested = useMemo(
    () => (person ? suggestedFor(filtered, { sex: person.sex, age: person.age }) : []),
    [filtered, person],
  );

  const row = (d: QuestionnaireDef) =>
    renderRow ? (
      renderRow(d)
    ) : (
      <QuestionnaireRow key={d.key} def={d} onPick={onPick} takenOn={takenOn?.[d.key]} />
    );

  return (
    <div className="space-y-4">
      {available.length > SEARCH_THRESHOLD && (
        <div className="relative">
          <Search
            className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden
          />
          <Input
            type="search"
            aria-label="Find a questionnaire"
            placeholder="Find a questionnaire…"
            className="pl-8"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      )}

      {filtered.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          No questionnaire matches “{query.trim()}”.
        </p>
      ) : (
        <>
          {suggested.length > 0 && (
            <section
              role="group"
              aria-label={`Suggested for ${person!.name}`}
              className="space-y-2"
            >
              <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                Suggested for {person!.name}
              </h3>
              {suggested.map(row)}
            </section>
          )}
          {groups.map((group) => (
            <section key={group.category} className="space-y-2">
              <h3 className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                {group.label}
              </h3>
              {group.defs.map(row)}
            </section>
          ))}
        </>
      )}
    </div>
  );
}

/** The default row. Kept exported so a caller can compose it inside its own `renderRow`. */
export function QuestionnaireRow({
  def,
  onPick,
  takenOn,
}: {
  def: QuestionnaireDef;
  onPick: (key: string) => void;
  takenOn?: string;
}) {
  useFormatPreferences();
  const hint = audienceHint(def);
  return (
    <button
      type="button"
      onClick={() => onPick(def.key)}
      className="w-full rounded-md border bg-card p-3 text-left transition hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <p className="text-sm font-medium">{def.name}</p>
      {def.description && <p className="text-xs text-muted-foreground">{def.description}</p>}
      <p className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-muted-foreground/80">
        {hint && <span>{hint}</span>}
        {takenOn && <span className="font-medium text-primary">Last taken {formatDate(takenOn)}</span>}
      </p>
    </button>
  );
}
