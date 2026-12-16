// "What does an attacker get?": an interactive compromise matrix built on the diagram
// language (../diagram). Import only from this folder:
//
//   import { AttackerMatrix, DataKind, Scenario, Yield, Rule, Preset } from "@site/src/components/attacker";
//
// Inside <AttackerMatrix>, in this order:
//   <DataKind id short label tier>   one column: what the data is (Markdown)
//   <Scenario id label group grants> one tickable compromise: a paragraph saying what it is,
//     <Yield rows verdict>           then its verdict for one or more kinds, with the reason
//   <Rule id label needs grants>     what a combination adds; yields as for a Scenario
//   <Preset label ticks>             a button for a common combination
//
// Ids in rows, grants, needs and ticks are space-separated. A Scenario without `grants` must
// give every kind exactly one verdict; one with `grants` counts as the scenarios it names and
// may add verdicts of its own. A Rule with no yields and no grants is a note shown when it
// applies. The data is checked when the page renders, so a gap fails the build.
//
// Write each reason so it reads on its own, naming the data in its first sentence: the
// llms.txt export keeps the Markdown text but drops every prop, so it loses the verdict and
// the column the reason belongs to.
export { AttackerMatrix } from "./AttackerMatrix";
export { DataKind, Scenario, Yield, Rule, Preset } from "./parts";
export type { Verdict } from "./model";
