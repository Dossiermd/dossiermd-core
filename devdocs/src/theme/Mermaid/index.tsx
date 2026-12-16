// Replaces @docusaurus/theme-mermaid's <Mermaid> to fix a render race.
//
// The stock component renders every diagram as soon as it mounts, and again when the colour
// mode resolves. On a page opened in dark mode that means two renders per diagram, all at
// once, through Mermaid's single global instance, reusing one element id per diagram. The
// renders interfere and some diagrams come out empty (on the architecture overview, two of
// four, every time). Mermaid itself renders the same sources without error.
//
// This version renders one diagram at a time (a module-level queue), uses a fresh id for
// every render, and drops the result of a render that a newer one has replaced.
//
// It also draws diagrams in the marketing site's diagram style (./diagramStyles.ts), lays
// them out more tightly than Mermaid's defaults, and stops them shrinking below a readable
// size.
//
// The d3-transition import is for its side effect: it adds `.transition()` to d3 selections.
// Mermaid's hover tooltips call it, but Mermaid imports only `select` from d3, which declares
// itself free of side effects, so the bundler never loads d3-transition and hovering a diagram
// node threw "tooltipElem.transition is not a function". Keep its version equal to Mermaid's so
// there is one copy of d3-selection.
import "d3-transition";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import ErrorBoundary from "@docusaurus/ErrorBoundary";
import { ErrorBoundaryErrorMessageFallback, useColorMode } from "@docusaurus/theme-common";
import { MermaidContainerClassName, useMermaidConfig } from "@docusaurus/theme-mermaid/client";
import { loadMermaid } from "@docusaurus/theme-mermaid/lib/client/loadMermaid.js";
import type { MermaidConfig, RenderResult } from "mermaid";
import { DIAGRAM_CSS } from "./diagramStyles";

const FONT = '"Hanken Grotesk", system-ui, sans-serif';

// Most colour comes from DIAGRAM_CSS through the page's CSS variables. These variables set
// what Mermaid computes from them, and fill anything the stylesheet does not reach.
const LIGHT = {
  darkMode: false,
  dropShadow: "none",
  fontFamily: FONT,
  fontSize: "14px",
  background: "#fdfbf7",
  primaryColor: "#fdfbf7",
  primaryBorderColor: "#d6cec0",
  primaryTextColor: "#221f1a",
  secondaryColor: "#f3efe7",
  secondaryBorderColor: "#d6cec0",
  tertiaryColor: "#fdfbf7",
  tertiaryBorderColor: "#e6e0d4",
  lineColor: "#b3ab9c",
  textColor: "#221f1a",
  edgeLabelBackground: "#fdfbf7",
  clusterBkg: "#f3efe7",
  clusterBorder: "#f3efe7",
  noteBkgColor: "#f6ecd7",
  noteBorderColor: "#dcc49a",
  noteTextColor: "#221f1a",
  actorBkg: "#fdfbf7",
  actorBorder: "#d6cec0",
  actorTextColor: "#221f1a",
  actorLineColor: "#d6cec0",
  signalColor: "#6e695d",
  signalTextColor: "#3f3b33",
  labelBoxBkgColor: "#f3efe7",
  labelBoxBorderColor: "#d6cec0",
  activationBkgColor: "#f3efe7",
  activationBorderColor: "#d6cec0",
};

const DARK = {
  darkMode: true,
  dropShadow: "none",
  fontFamily: FONT,
  fontSize: "14px",
  background: "#201d19",
  primaryColor: "#201d19",
  primaryBorderColor: "#443d34",
  primaryTextColor: "#f3eee4",
  secondaryColor: "#1a1714",
  secondaryBorderColor: "#443d34",
  tertiaryColor: "#201d19",
  tertiaryBorderColor: "#322d26",
  lineColor: "#6c6458",
  textColor: "#f3eee4",
  edgeLabelBackground: "#201d19",
  clusterBkg: "#1a1714",
  clusterBorder: "#1a1714",
  noteBkgColor: "#3a2f1c",
  noteBorderColor: "#6e5a33",
  noteTextColor: "#f3eee4",
  actorBkg: "#201d19",
  actorBorder: "#443d34",
  actorTextColor: "#f3eee4",
  actorLineColor: "#443d34",
  signalColor: "#a69e90",
  signalTextColor: "#d9d2c5",
  labelBoxBkgColor: "#1a1714",
  labelBoxBorderColor: "#443d34",
  activationBkgColor: "#1a1714",
  activationBorderColor: "#443d34",
};

// Mermaid sizes a diagram for its labels, and the page scales the SVG down to fit the text
// column. Tighter spacing keeps more diagrams at full size; wrapping keeps a sequence
// diagram's width to its participants instead of its longest message.
const LAYOUT: MermaidConfig = {
  flowchart: { nodeSpacing: 36, rankSpacing: 48, padding: 14, diagramPadding: 4 },
  sequence: {
    wrap: true,
    diagramMarginX: 4,
    diagramMarginY: 4,
    // Wide enough that a path like /auth/passkey-factor/complete fits on one line between
    // neighbouring participants: Mermaid hyphenates a word that does not.
    width: 150,
    height: 44,
    actorMargin: 70,
    boxMargin: 8,
    boxTextMargin: 6,
    noteMargin: 10,
    messageMargin: 34,
    mirrorActors: false,
    actorFontFamily: FONT,
    actorFontSize: 14,
    actorFontWeight: 600,
    messageFontFamily: FONT,
    messageFontSize: 14,
    messageFontWeight: 500,
    noteFontFamily: FONT,
    noteFontSize: 13,
  },
  er: { diagramPadding: 4, fontSize: 14, nodeSpacing: 56 },
  state: { padding: 10 },
};

// Below this share of its drawn width a diagram's 14px labels would render under 10.5px (the
// marketing site's floor for diagram text), so the diagram stops shrinking and its plate
// scrolls sideways instead.
const MIN_SCALE = 0.75;

function useBrandMermaidConfig(): MermaidConfig {
  const base = useMermaidConfig();
  const { colorMode } = useColorMode();
  return useMemo(
    () => ({
      ...base,
      ...LAYOUT,
      theme: "base",
      fontFamily: FONT,
      themeVariables: colorMode === "dark" ? DARK : LIGHT,
      themeCSS: DIAGRAM_CSS,
    }),
    [base, colorMode],
  );
}

// Mermaid measures label text while it lays a diagram out. Rendering before the brand font
// has loaded measures the fallback font, and the labels come out spaced for it.
function fontsReady(): Promise<unknown> {
  return Promise.all([
    document.fonts.load(`500 14px ${FONT}`),
    document.fonts.load(`600 14px ${FONT}`),
  ]).catch(() => undefined);
}

let queue: Promise<unknown> = Promise.resolve();
let counter = 0;

function renderInTurn(text: string, config: MermaidConfig): Promise<RenderResult> {
  const id = `mermaid-svg-${Date.now().toString(36)}-${(counter += 1)}`;
  const job = queue.then(async () => {
    const [mermaid] = await Promise.all([loadMermaid(), fontsReady()]);
    mermaid.initialize(config);
    try {
      return await mermaid.render(id, text);
    } catch (e) {
      // Mermaid leaves an error SVG in the document when a render fails.
      document.querySelector(`#d${id}`)?.remove();
      throw e;
    }
  });
  queue = job.catch(() => undefined);
  return job;
}

function MermaidRenderer({ value }: { value: string }): ReactNode {
  const config = useBrandMermaidConfig();
  const [result, setResult] = useState<RenderResult | null>(null);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let current = true;
    renderInTurn(value, config).then(
      (r) => current && setResult(r),
      (e) =>
        current &&
        setResult(() => {
          // Rethrow inside a state update so the error boundary below shows it.
          throw e;
        }),
    );
    return () => {
      current = false;
    };
  }, [value, config]);

  useEffect(() => {
    const container = ref.current;
    if (!result || !container) return undefined;
    result.bindFunctions?.(container);
    const svg = container.querySelector("svg");
    const width = svg?.viewBox.baseVal?.width;
    if (svg && width) svg.style.minWidth = `${Math.round(width * MIN_SCALE)}px`;
    // A plate that scrolls sideways must be reachable from the keyboard.
    const observer = new ResizeObserver(() => {
      if (container.scrollWidth > container.clientWidth) container.tabIndex = 0;
      else container.removeAttribute("tabindex");
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, [result]);

  if (result === null) return null;
  return (
    <div
      ref={ref}
      className={MermaidContainerClassName}
      // The SVG comes from Mermaid rendering a diagram written in this repository.
      dangerouslySetInnerHTML={{ __html: result.svg }}
    />
  );
}

export default function Mermaid(props: { value: string }): ReactNode {
  return (
    <ErrorBoundary fallback={(params) => <ErrorBoundaryErrorMessageFallback {...params} />}>
      <MermaidRenderer {...props} />
    </ErrorBoundary>
  );
}
