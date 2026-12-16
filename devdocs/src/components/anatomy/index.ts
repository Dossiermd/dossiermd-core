// Exploded views of files ("anatomy" diagrams), in the diagram language. Use inside a
// <Diagram> from src/components/diagram, with a <Details> after the tree:
//
//   <Diagram title="…"><Anatomy><FileRoot …><Entry …/></FileRoot><Details>…</Details></Anatomy><Legend /></Diagram>
//
// Every Entry and the FileRoot is a selectable part; give each a <Detail>.
export { Anatomy, FileRoot, Entry, Folder } from "./Anatomy";
