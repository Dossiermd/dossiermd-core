// The egress map: every outbound connection the server can make, one row each. The left
// column is the server, inside a dashed boundary; each row's arrow crosses it to a
// destination outside. The destination is a library <Node> with a `part`, so the flow's text
// is a <Detail> in the page's MDX. Rows are written in the MDX, so every claim (the source
// container, when it happens, whether it is on by default and the setting that stops it) sits
// next to its detail and its table row.
import clsx from "clsx";
import { createContext, useContext, type ReactNode } from "react";
import { Node, type Shape } from "@site/src/components/diagram";
import { Chevron, usePicked } from "./shared";
import styles from "./egress.module.css";

const Picked = createContext<string | null>(null);

/** The plate's content: the server boundary and the rows. Put it inside a <Diagram>. */
export function EgressMap({ defaultPart, children }: { defaultPart: string; children: ReactNode }) {
  const [picked, onClick] = usePicked(defaultPart);
  return (
    <div className={styles.frame}>
      <div className={styles.egress} onClick={onClick}>
        <div className={styles.server} aria-hidden="true">
          <span className={styles.serverLabel}>Your server</span>
        </div>
        <span className={styles.outsideLabel} aria-hidden="true">
          Outside
        </span>
        <Picked.Provider value={picked}>{children}</Picked.Provider>
      </div>
    </div>
  );
}

/** A heading over a run of rows: what kind of destination they go to. */
export function EgressGroup({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={styles.group} role="group" aria-label={label}>
      <p className={styles.groupLabel}>{label}</p>
      {children}
    </div>
  );
}

export type EgressStatus = "on" | "off" | "action" | "setup" | "dev" | "guide";

const STATUS: Record<EgressStatus, string> = {
  on: "On by default",
  off: "Off by default",
  action: "Only when someone acts",
  setup: "Set-up only",
  dev: "Development only",
  guide: "In the guide's proxy",
};

/** Text with `backticked` runs shown as code. Props cannot hold Markdown. */
function Inline({ text }: { text: string }) {
  const parts = text.split("`");
  return (
    <>
      {parts.map((part, i) =>
        i % 2 === 1 ? (
          <code key={i} className={styles.code}>
            {part}
          </code>
        ) : (
          part
        ),
      )}
    </>
  );
}

/**
 * One outbound connection. `from` names the containers that make it ("worker", "api,
 * worker"); `when` is what starts it, in a few words; `off` is the exact setting that stops
 * it, or "none" where no setting does. Where a setting is not the answer (a job that runs only
 * when someone runs it), give `note` instead of `off`. The destination is the selectable part.
 */
export function EgressRow({
  part,
  label,
  sub,
  shape = "service",
  from,
  when,
  status,
  off,
  note,
  children,
}: {
  part: string;
  label: string;
  sub?: string;
  shape?: Shape;
  from: string;
  when: string;
  status: EgressStatus;
  off?: string;
  note?: string;
  children?: ReactNode;
}) {
  const picked = useContext(Picked);
  const on = picked === part;
  return (
    <div className={clsx(styles.row, on && styles.rowOn)}>
      <span className={styles.from}>
        <span className={styles.srOnly}>From </span>
        {from.split(",").map((name) => (
          <span key={name} className={styles.source}>
            {name.trim()}
          </span>
        ))}
      </span>
      <span className={styles.when}>{when}</span>
      <span className={styles.arrow} aria-hidden="true">
        <span className={styles.shaft}>
          <Chevron />
        </span>
      </span>
      <span className={styles.dest}>
        <span className={styles.srOnly}> to </span>
        <Node shape={shape} label={label} sub={sub} part={part}>
          {children}
        </Node>
      </span>
      <span className={styles.meta}>
        <span className={clsx(styles.status, status === "on" && styles.statusOn)}>
          {STATUS[status]}
        </span>
        <span className={styles.off}>
          {note !== undefined ? (
            <Inline text={note} />
          ) : off === "none" ? (
            <strong>No off switch</strong>
          ) : (
            <>
              <span className={styles.offLabel}>Off: </span>
              <Inline text={off ?? ""} />
            </>
          )}
        </span>
      </span>
    </div>
  );
}
