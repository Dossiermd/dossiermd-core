// The clickable map of a self-hosted install: clients, the reverse proxy, the containers of
// docker-compose.yml on their four networks, and what sits outside the server. Each part is
// a library <Node> with a `part`, so its text is a <Detail> in the page's MDX, where gh:
// links are checked. Every port and network here is a claim about docker-compose.yml and
// the install guide's override; change them together.
//
// Layout: a plain grid that reflows by the map's own width (container queries). Once the
// page is interactive and the map is wide enough, an SVG layer draws the connectors between
// the parts; the selected part's connectors are drawn in the selection colour. Below that
// width, and without scripting, the <Down> connectors in the flow carry the same links as
// text.
import clsx from "clsx";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Datum, Key, Node } from "@site/src/components/diagram";
import { Bound, Down, usePicked } from "./shared";
import styles from "./sysmap.module.css";

/** Narrower than this, the map is a column of rows and draws no lines (matches the CSS). */
const WIDE = 640;

function Cell({ id, children }: { id: string; children: ReactNode }) {
  return (
    <span className={styles.cell} data-sm={id}>
      {children}
    </span>
  );
}

type Edge = {
  id: string;
  /** The parts this connector belongs to: it is highlighted when any of them is selected. */
  ends: string[];
  d: string;
};
type Label = { x: number; y: number; text: string; ends: string[] };
type Drawing = { width: number; height: number; edges: Edge[]; labels: Label[] };

type Box = { left: number; right: number; top: number; bottom: number; cx: number; cy: number };

/** An orthogonal path through `points`, with rounded corners. */
function path(points: [number, number][], radius = 8): string {
  let d = `M${points[0][0]},${points[0][1]}`;
  for (let i = 1; i < points.length; i += 1) {
    const [x, y] = points[i];
    const next = points[i + 1];
    if (!next) {
      d += ` L${x},${y}`;
      break;
    }
    const [px, py] = points[i - 1];
    const inLen = Math.hypot(x - px, y - py);
    const outLen = Math.hypot(next[0] - x, next[1] - y);
    const r = Math.min(radius, inLen / 2, outLen / 2);
    if (r < 0.5) {
      d += ` L${x},${y}`;
      continue;
    }
    const ax = x - ((x - px) / inLen) * r;
    const ay = y - ((y - py) / inLen) * r;
    const bx = x + ((next[0] - x) / outLen) * r;
    const by = y + ((next[1] - y) / outLen) * r;
    d += ` L${ax},${ay} Q${x},${y} ${bx},${by}`;
  }
  return d;
}

function measure(root: HTMLElement): Drawing | null {
  const base = root.getBoundingClientRect();
  const boxes = new Map<string, Box>();
  root.querySelectorAll<HTMLElement>("[data-sm]").forEach((el) => {
    const r = el.getBoundingClientRect();
    const left = r.left - base.left;
    const top = r.top - base.top;
    boxes.set(el.dataset.sm as string, {
      left,
      right: left + r.width,
      top,
      bottom: top + r.height,
      cx: left + r.width / 2,
      cy: top + r.height / 2,
    });
  });
  const b = (id: string) => boxes.get(id);
  const clients = b("clients");
  const edge = b("edge");
  const dev = b("dev");
  const api = b("api");
  const worker = b("worker");
  const defnet = b("defnet");
  const server = b("server");
  const internal = b("internal");
  const outside = b("outside-row");
  if (!clients || !edge || !dev || !api || !worker || !defnet || !server || !internal || !outside) {
    return null;
  }
  const edges: Edge[] = [];
  const labels: Label[] = [];
  const clientParts = ["web", "console", "android", "ios", "scripts", "assistants"];

  // Every client reaches the proxy on 443, through the server's and the network's edges.
  edges.push({
    id: "clients-edge",
    ends: [...clientParts, "edge"],
    d: path([
      [edge.cx, clients.bottom + 2],
      [edge.cx, edge.top - 3],
    ]),
  });
  labels.push({
    x: edge.cx + 10,
    y: (clients.bottom + server.top) / 2,
    text: "HTTPS · 443",
    ends: [...clientParts, "edge"],
  });

  // The proxy passes /api to the API; in development the Vite servers do.
  const midY = (Math.max(edge.bottom, dev.bottom) + api.top) / 2;
  edges.push({
    id: "edge-api",
    ends: ["edge", "api"],
    d: path([
      [edge.cx, edge.bottom + 2],
      [edge.cx, midY],
      [api.cx, midY],
      [api.cx, api.top - 3],
    ]),
  });
  labels.push({ x: api.cx + 10, y: midY - 7, text: "HTTP · 8000", ends: ["edge", "api"] });
  edges.push({
    id: "dev-api",
    ends: ["dev", "api"],
    d: path([
      [dev.cx, dev.bottom + 2],
      [dev.cx, midY + 9],
      [api.cx + 16, midY + 9],
      [api.cx + 16, api.top - 3],
    ]),
  });

  // The API and worker join each internal network: one bus under them, a drop into each.
  const busY = (defnet.bottom + internal.top) / 2;
  const nets: [string, string[]][] = [
    ["datanet", ["db", "redis"]],
    ["kmsnet", ["kms"]],
    ["scannet", ["clamav"]],
    ["ainet", ["ai", "ollama"]],
  ];
  for (const [source, box] of [
    ["api", api],
    ["worker", worker],
  ] as const) {
    for (const [net, members] of nets) {
      const target = b(net);
      if (!target) continue;
      edges.push({
        id: `${source}-${net}`,
        ends: [source, ...members],
        d: path([
          [box.cx, box.bottom + 2],
          [box.cx, busY],
          [target.cx, busY],
          [target.cx, target.top - 3],
        ]),
      });
    }
  }

  // The recovery service sits under the key service, so its links run in the gutters beside
  // that column: the API and worker come in from the left on recovery_hsm_internal, the web
  // dev server from the right on recovery_cancel_internal, and its own SMTP connection
  // leaves from the bottom on recovery_hsm_egress.
  const datanet = b("datanet");
  const recnet = b("recnet");
  const pull = b("pull");
  const internet = b("internet");
  const branchY = (server.bottom + outside.top) / 2;
  if (datanet && recnet) {
    const gutterX = datanet.right + 8;
    for (const [source, box] of [
      ["api", api],
      ["worker", worker],
    ] as const) {
      edges.push({
        id: `${source}-recnet`,
        ends: [source, "recovery"],
        d: path([
          [box.cx, box.bottom + 2],
          [box.cx, busY],
          [gutterX, busY],
          [gutterX, recnet.cy],
          [recnet.left - 3, recnet.cy],
        ]),
      });
    }
  }
  if (recnet && pull) {
    const gutterX = (worker.right + pull.left) / 2;
    edges.push({
      id: "dev-recnet",
      ends: ["dev", "recovery"],
      d: path([
        [dev.cx + 16, dev.bottom + 2],
        [dev.cx + 16, midY],
        [gutterX, midY],
        [gutterX, recnet.cy],
        [recnet.right + 3, recnet.cy],
      ]),
    });
  }
  if (recnet && internet) {
    edges.push({
      id: "recnet-internet",
      ends: ["recovery", "internet"],
      d: path([
        [recnet.cx, recnet.bottom + 2],
        [recnet.cx, branchY - 10],
        [internet.cx - 16, branchY - 10],
        [internet.cx - 16, internet.top - 3],
      ]),
    });
  }

  const ai = b("ai");
  const ollama = b("ollama");
  if (ai && ollama) {
    edges.push({
      id: "ai-ollama",
      ends: ["ai", "ollama"],
      d: path([
        [ai.cx, ai.bottom + 2],
        [ai.cx, ollama.top - 3],
      ]),
    });
  }

  // What leaves the server: out of the default network, down the server's right gutter.
  const trunkX = server.right - 18;
  const outTargets: [string, string[]][] = [
    ["parser", ["api", "worker", "parser"]],
    ["internet", ["api", "worker", "pull", "edge", "dev", "internet"]],
  ];
  for (const [id, ends] of outTargets) {
    const target = b(id);
    if (!target) continue;
    edges.push({
      id: `out-${id}`,
      ends,
      d: path([
        [defnet.right, defnet.cy],
        [trunkX, defnet.cy],
        [trunkX, branchY],
        [target.cx, branchY],
        [target.cx, target.top - 3],
      ]),
    });
  }

  return { width: base.width, height: base.height, edges, labels };
}

function Lines({ drawing, picked }: { drawing: Drawing; picked: string }) {
  const on = (ends: string[]) => ends.includes(picked);
  // Selected connectors last, so they draw over the shared bus segments.
  const edges = [...drawing.edges].sort((a, b) => Number(on(a.ends)) - Number(on(b.ends)));
  return (
    <>
      <svg
        className={styles.lines}
        width={drawing.width}
        height={drawing.height}
        viewBox={`0 0 ${drawing.width} ${drawing.height}`}
        aria-hidden="true"
        focusable="false"
      >
        <defs>
          {["plain", "on"].map((kind) => (
            <marker
              key={kind}
              id={`sm-head-${kind}`}
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="10"
              markerHeight="10"
              markerUnits="userSpaceOnUse"
              orient="auto-start-reverse"
            >
              <path
                d="M1.5 1.5 8 5l-6.5 3.5"
                fill="none"
                className={kind === "on" ? styles.headOn : styles.head}
              />
            </marker>
          ))}
        </defs>
        {edges.map((e) => (
          <path
            key={e.id}
            d={e.d}
            className={clsx(styles.line, on(e.ends) && styles.lineOn)}
            markerEnd={`url(#sm-head-${on(e.ends) ? "on" : "plain"})`}
          />
        ))}
      </svg>
      {drawing.labels.map((l) => (
        <span
          key={l.text}
          className={clsx(styles.lineLabel, on(l.ends) && styles.lineLabelOn)}
          style={{ left: l.x, top: l.y }}
          aria-hidden="true"
        >
          {l.text}
        </span>
      ))}
    </>
  );
}

function useDrawing(ref: React.RefObject<HTMLDivElement | null>) {
  const [drawing, setDrawing] = useState<Drawing | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        setDrawing(el.clientWidth >= WIDE ? measure(el) : null);
      });
    };
    const observer = new ResizeObserver(update);
    observer.observe(el);
    // Web fonts change node sizes after the first measure.
    document.fonts?.ready.then(update).catch(() => undefined);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [ref]);
  return drawing;
}

/** The map. Put it inside a <Diagram defaultPart="api">, with a <Detail> for every part. */
export function SystemMap({ defaultPart = "api" }: { defaultPart?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const drawing = useDrawing(ref);
  const [picked, onClick] = usePicked(defaultPart);
  return (
    <div className={styles.frame}>
      <div ref={ref} className={clsx(styles.sysmap, drawing && styles.drawn)} onClick={onClick}>
        {drawing && <Lines drawing={drawing} picked={picked} />}

        <div className={styles.zone} role="group" aria-label="Clients" data-sm="clients">
          <span className={styles.zoneLabel} aria-hidden="true">
            Clients
          </span>
          <div className={styles.clients}>
            <Cell id="web">
              <Node shape="device" label="Web app" sub="in a browser" part="web">
                <Datum tier={1} state="plain">page memory</Datum>
              </Node>
            </Cell>
            <Cell id="console">
              <Node shape="device" label="Operator console" sub="in a browser" part="console" />
            </Cell>
            <Cell id="android">
              <Node shape="device" label="Android app" sub="phone" part="android">
                <Datum tier={1} state="cipher">offline copy</Datum>
              </Node>
            </Cell>
            <Cell id="ios">
              <Node shape="device" label="iOS app" sub="phone" part="ios">
                <Datum tier={1} state="cipher">offline copy</Datum>
              </Node>
            </Cell>
            <Cell id="scripts">
              <Node shape="actor" label="Scripts, Home Assistant" sub="/api/v1, access token" part="scripts" />
            </Cell>
            <Cell id="assistants">
              <Node shape="actor" label="AI assistants" sub="/api/v1/mcp, optional" part="assistants" />
            </Cell>
          </div>
        </div>

        <Down label="HTTPS on port 443, to the reverse proxy" />

        <Bound label="Your server" id="server" className={styles.server}>
          <Bound label="default network · internet access" id="defnet" className={styles.defnet}>
            <div className={styles.tier}>
              <Cell id="edge">
                <Node shape="network" label="Reverse proxy" sub="edge (Caddy) · 80, 443" part="edge">
                  <Datum tier={1} state="plain">requests, after TLS</Datum>
                </Node>
              </Cell>
              <Cell id="dev">
                <Node shape="service" label="Dev servers" sub="development only · 7401, 7402" part="dev" />
              </Cell>
            </div>

            <Down label="HTTP on port 8000, to the API" />

            <div className={styles.tier}>
              <Cell id="api">
                <Node shape="service" label="API" sub="api · 8000" part="api">
                  <Datum tier={1} state="plain">in memory</Datum>
                  <Key>family DEK</Key>
                </Node>
              </Cell>
              <Cell id="worker">
                <Node shape="service" label="Worker" sub="worker · no port" part="worker">
                  <Datum tier={1} state="plain">in memory</Datum>
                  <Key>family DEK</Key>
                </Node>
              </Cell>
              <Cell id="pull">
                <Node shape="service" label="Model download" sub="ollama-pull · optional" part="pull" />
              </Cell>
            </div>
          </Bound>

          <Down label="The API and the worker join each internal network" />

          <div className={styles.internal} data-sm="internal">
            <Bound label="data_internal" id="datanet" className={styles.net}>
              <Cell id="db">
                <Node shape="store" label="PostgreSQL" sub="db · 5432" part="db">
                  <Datum tier={0} state="plain">metadata</Datum>
                  <Datum tier={1} state="cipher">content</Datum>
                  <Datum tier={2} state="cipher">private items</Datum>
                  <Key wrapped>family keys, sealed</Key>
                </Node>
              </Cell>
              <Cell id="redis">
                <Node shape="store" label="Redis" sub="redis · 6379" part="redis">
                  <Datum tier={0} state="plain">job ids, events</Datum>
                </Node>
              </Cell>
            </Bound>
            <div className={styles.stack}>
              <Bound label="kms_internal" id="kmsnet" className={styles.net}>
                <Cell id="kms">
                  <Node shape="key" label="Key service" sub="kms · 8002" part="kms">
                    <Key>master key</Key>
                  </Node>
                </Cell>
              </Bound>
              <Bound label="scan_internal" id="scannet" className={styles.net}>
                <Cell id="clamav">
                  <Node shape="service" label="Malware scanner" sub="clamav · 3310 · optional" part="clamav">
                    <Datum tier={1} state="plain">file bytes</Datum>
                  </Node>
                </Cell>
                <Down small flowOnly label="Signatures come from clamav-update, on the default network, through a volume" />
              </Bound>
              <Bound label="recovery_hsm_internal" id="recnet" className={styles.net}>
                <Down small flowOnly label="Also from the web server, on recovery_cancel_internal: cancel links only" />
                <Cell id="recovery">
                  <Node shape="key" label="Recovery service" sub="recovery-hsm · 8003" part="recovery">
                    <Datum tier={0} state="plain">holds, timers</Datum>
                    <Key>escrow key</Key>
                  </Node>
                </Cell>
                <Down small flowOnly label="SMTP, out on its own network, recovery_hsm_egress" />
              </Bound>
            </div>
            <Bound label="ai_internal" id="ainet" className={styles.net}>
              <Cell id="ai">
                <Node shape="service" label="AI sidecar" sub="ai · 8001" part="ai">
                  <Datum tier={1} state="plain">model inputs</Datum>
                </Node>
              </Cell>
              <Down small label="HTTP · 11434" />
              <Cell id="ollama">
                <Node shape="service" label="Local language model" sub="ollama · 11434" part="ollama">
                  <Datum tier={1} state="plain">prompts</Datum>
                </Node>
              </Cell>
            </Bound>
          </div>
        </Bound>

        <Down label="Out of the server, from the default network" />

        <div className={styles.zone} role="group" aria-label="Outside your server">
          <span className={styles.zoneLabel} aria-hidden="true">
            Outside your server
          </span>
          <div className={styles.outside} data-sm="outside-row">
            <Cell id="parser">
              <Node shape="service" label="Parser runner" sub="a separate host · optional" part="parser">
                <Datum tier={1} state="plain">document bytes</Datum>
              </Node>
            </Cell>
            <Cell id="internet">
              <Node shape="network" label="Outside services" sub="mail, connectors, catalogues: the egress map" part="internet" />
            </Cell>
          </div>
        </div>
      </div>
    </div>
  );
}
