// The diagram grammar of the marketing site's /safety pages, applied to Mermaid: paper nodes with a hairline edge and rounded corners,
// soft connectors, muted labels, and colour only where a diagram asks for it:
//
//   node:::focus   the thing the diagram explains (teal)
//   node:::never   the thing that never happens (dashed clay)
//
// Mermaid nests this CSS under the diagram's own id, after its theme rules, so these
// rules win over the theme without !important. Colours are the --dm-diagram-* tokens in
// src/css/custom.css, so one stylesheet serves light and dark mode. Mermaid writes some
// colours (ER rows, sequence arrowheads) as SVG attributes, which any CSS rule overrides.
export const DIAGRAM_CSS = `
  /* ---- Flowcharts and state diagrams ---- */
  .node rect, .node polygon, .node path, .node circle, .node ellipse {
    fill: var(--dm-diagram-fill);
    stroke: var(--dm-diagram-stroke);
    stroke-width: 1.25px;
  }
  .node rect { rx: 12px; ry: 12px; }
  .node, .node *, .actor { filter: none !important; }
  /* An ER entity with attributes is drawn as square paths; one without is a rect. Keep both
     square so the entities match. */
  .node[id*="-entity-"] rect { rx: 0; ry: 0; }
  .node .nodeLabel, .node .nodeLabel p, .node text {
    color: var(--dm-ink);
    fill: var(--dm-ink);
    font-weight: 600;
  }
  .node.focus rect, .node.focus polygon, .node.focus path, .node.focus circle {
    fill: var(--dm-diagram-focus-fill);
    stroke: var(--dm-diagram-focus-stroke);
  }
  .node.focus .nodeLabel, .node.focus .nodeLabel p { color: var(--dm-diagram-focus-text); }
  .node.never rect, .node.never polygon, .node.never path, .node.never circle {
    fill: var(--dm-diagram-never-fill);
    stroke: var(--dm-diagram-never-stroke);
    stroke-dasharray: 4 4;
  }
  .node.never .nodeLabel, .node.never .nodeLabel p { color: var(--dm-diagram-never-text); }

  .flowchart-link, .transition, .relationshipLine {
    stroke: var(--dm-diagram-line);
    stroke-width: 1.5px;
  }
  .edge-pattern-dotted, .edge-pattern-dashed { stroke-dasharray: 4 4; }
  .marker, .marker path, .arrowMarkerPath, .marker circle {
    fill: var(--dm-diagram-line);
    stroke: var(--dm-diagram-line);
  }
  .marker.er, .marker.er path, .marker.er circle { fill: var(--dm-diagram-fill); }

  .edgeLabel, .edgeLabel p, .edgeLabel span {
    background-color: var(--dm-diagram-plate);
    color: var(--dm-muted);
    font-size: 13px;
    font-weight: 500;
  }  .edgeLabel rect, .labelBkg { fill: var(--dm-diagram-plate); background-color: var(--dm-diagram-plate); opacity: 1; }

  .cluster rect {
    fill: var(--dm-diagram-cluster);
    stroke: none;
    rx: 14px;
    ry: 14px;
  }
  .cluster-label .nodeLabel, .cluster-label .nodeLabel p, .cluster-label span {
    color: var(--dm-muted);
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
  }

  /* ---- State diagrams ---- */
  .stateGroup rect, .statediagram-state rect.basic, .statediagram-state rect.divider {
    fill: var(--dm-diagram-fill);
    stroke: var(--dm-diagram-stroke);
  }
  .node circle.state-start { fill: var(--dm-ink); stroke: var(--dm-ink); }
  /* The end state: a ring around a dot. Its node has no class of its own, only an id. */
  .node[id*="_end-"] .outer-path > path:nth-child(2) { stroke: var(--dm-ink); stroke-width: 1.5px; }
  .node[id*="_end-"] .outer-path > g path { fill: var(--dm-ink); stroke: var(--dm-ink); }

  /* ---- Entity-relationship diagrams ---- */
  .outer-path path:first-child { fill: var(--dm-diagram-header); }
  .row-rect-odd path:first-child { fill: var(--dm-diagram-fill); }
  .row-rect-even path:first-child { fill: var(--dm-diagram-row); }
  .outer-path path, .row-rect-odd path, .row-rect-even path, .divider path {
    stroke: var(--dm-diagram-stroke);
  }
  .outer-path path:last-child { stroke-width: 1.25px; }
  .label.name .nodeLabel, .label.name .nodeLabel p { font-weight: 700; letter-spacing: 0.02em; }
  .label.attribute-type .nodeLabel, .label.attribute-type .nodeLabel p,
  .label.attribute-keys .nodeLabel, .label.attribute-keys .nodeLabel p {
    color: var(--dm-muted);
    font-weight: 500;
  }
  .label.attribute-name .nodeLabel, .label.attribute-name .nodeLabel p { font-weight: 500; }

  /* ---- Sequence diagrams ---- */
  rect.actor {
    fill: var(--dm-diagram-fill);
    stroke: var(--dm-diagram-stroke);
    stroke-width: 1.25px;
    rx: 10px;
    ry: 10px;
  }
  text.actor, text.actor > tspan { fill: var(--dm-ink); font-weight: 600; }
  .actor-line { stroke: var(--dm-diagram-stroke); stroke-dasharray: 3 4; }
  .messageLine0, .messageLine1 { stroke: var(--dm-diagram-message); stroke-width: 1.5px; }
  .messageLine1 { stroke-dasharray: 4 4; }
  #arrowhead path, #crosshead path, #filled-head path, #sequencenumber {
    fill: var(--dm-diagram-message);
    stroke: var(--dm-diagram-message);
  }
  .messageText { fill: var(--dm-body); font-weight: 500; }
  .note { fill: var(--dm-diagram-note-fill); stroke: var(--dm-diagram-note-stroke); rx: 8px; ry: 8px; }
  .noteText, .noteText > tspan { fill: var(--dm-ink); }
  .activation0, .activation1, .activation2 {
    fill: var(--dm-diagram-cluster);
    stroke: var(--dm-diagram-stroke);
  }
  .loopLine { stroke: var(--dm-diagram-stroke); stroke-dasharray: 4 4; stroke-width: 1.25px; }
  .labelBox { fill: var(--dm-diagram-cluster); stroke: var(--dm-diagram-stroke); }
  .labelText, .labelText > tspan {
    fill: var(--dm-muted);
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.06em;
  }
  .loopText, .loopText > tspan, .sectionTitle { fill: var(--dm-muted); font-weight: 500; }
`;
