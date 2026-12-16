/**
 * The playground kit: the frame and controls every lab is built from, so the four labs look
 * and behave as one. Labs add their own CSS module for what is specific to them and take
 * everything else from here. Colours come from the --dm-* tokens in src/css/custom.css, which
 * already handle dark mode.
 *
 * Rules every lab follows (devdocs/STYLE.md "Playground"):
 * - everything runs in the reader's browser: no fetch, no storage, no third-party script
 * - a status is never shown by colour alone (Status carries a word and a glyph)
 * - every control has a visible label; every chart or diagram has a text alternative
 */
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";
import BrowserOnly from "@docusaurus/BrowserOnly";
import clsx from "clsx";
import styles from "./kit.module.css";

/** The lab's frame. `children` is a function so the lab's code only loads in the browser. */
export function Lab({
  title,
  summary,
  onReset,
  children,
}: {
  title: string;
  summary?: ReactNode;
  onReset?: () => void;
  children: () => ReactNode;
}) {
  return (
    <section className={styles.lab} aria-label={title}>
      <header className={styles.labHead}>
        <div>
          <p className={styles.eyebrow}>Lab</p>
          <h2 className={styles.labTitle}>{title}</h2>
          {summary ? <p className={styles.labSummary}>{summary}</p> : null}
        </div>
        <div className={styles.labMeta}>
          <span className={styles.local} title="This lab makes no network requests and stores nothing.">
            Runs in your browser
          </span>
          {onReset ? (
            <Button variant="ghost" onClick={onReset}>
              Reset
            </Button>
          ) : null}
        </div>
      </header>
      <div className={styles.labBody}>
        <BrowserOnly fallback={<p className={styles.fallback}>This lab needs JavaScript. The text on this page describes what it shows.</p>}>
          {children}
        </BrowserOnly>
      </div>
    </section>
  );
}

/** A titled block inside a lab. */
export function Panel({
  title,
  hint,
  tone = "plain",
  actions,
  children,
  className,
}: {
  title?: ReactNode;
  hint?: ReactNode;
  tone?: "plain" | "sunken" | "focus";
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={clsx(styles.panel, styles[`panel_${tone}`], className)}>
      {title || actions ? (
        <div className={styles.panelHead}>
          <div>
            {title ? <h3 className={styles.panelTitle}>{title}</h3> : null}
            {hint ? <p className={styles.panelHint}>{hint}</p> : null}
          </div>
          {actions ? <div className={styles.panelActions}>{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </div>
  );
}

export function Button({
  variant = "secondary",
  className,
  type = "button",
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger" }) {
  return <button type={type} className={clsx(styles.button, styles[`button_${variant}`], className)} {...rest} />;
}

/** A labelled control. Pass the control as a function of the generated id. */
export function Field({
  label,
  hint,
  error,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: (ids: { id: string; describedBy?: string; invalid: boolean }) => ReactNode;
}) {
  const id = useId();
  const noteId = `${id}-note`;
  const note = error ?? hint;
  return (
    <div className={styles.field}>
      <label className={styles.label} htmlFor={id}>
        {label}
      </label>
      {children({ id, describedBy: note ? noteId : undefined, invalid: Boolean(error) })}
      {note ? (
        <p id={noteId} className={clsx(styles.note, error && styles.noteError)} role={error ? "alert" : undefined}>
          {note}
        </p>
      ) : null}
    </div>
  );
}

export function TextInput({ className, mono, ...rest }: InputHTMLAttributes<HTMLInputElement> & { mono?: boolean }) {
  return <input className={clsx(styles.input, mono && styles.mono, className)} spellCheck={false} autoComplete="off" {...rest} />;
}

export function Select({ className, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={clsx(styles.input, styles.select, className)} {...rest} />;
}

/** One choice from a few, shown side by side (a radio group). */
export function Segmented<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  const name = useId();
  return (
    <fieldset className={styles.segmented}>
      <legend className={styles.label}>{label}</legend>
      <div className={styles.segments}>
        {options.map((o) => (
          <label key={o.value} className={clsx(styles.segment, o.value === value && styles.segmentOn)}>
            <input type="radio" name={name} value={o.value} checked={o.value === value} onChange={() => onChange(o.value)} />
            <span>{o.label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function Toggle({
  label,
  hint,
  checked,
  onChange,
}: {
  label: ReactNode;
  hint?: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const id = useId();
  return (
    <div className={styles.toggle}>
      <input id={id} type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} aria-describedby={hint ? `${id}-hint` : undefined} />
      <div>
        <label htmlFor={id} className={styles.toggleLabel}>
          {label}
        </label>
        {hint ? (
          <p id={`${id}-hint`} className={styles.note}>
            {hint}
          </p>
        ) : null}
      </div>
    </div>
  );
}

const GLYPH = { ok: "✓", fail: "✕", warn: "!", info: "i" } as const;

/** A verdict. The word and the glyph carry the meaning; the colour only supports them. */
export function Status({ tone, children }: { tone: keyof typeof GLYPH; children: ReactNode }) {
  return (
    <span className={clsx(styles.status, styles[`status_${tone}`])}>
      <span className={styles.glyph} aria-hidden="true">
        {GLYPH[tone]}
      </span>
      {children}
    </span>
  );
}

/** Copies text and says so to screen readers. Returns the label to show on the button. */
export function useCopy(): { copied: boolean; copy: (text: string) => void } {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = useCallback((text: string) => {
    void navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 1800);
    });
  }, []);
  return { copied, copy };
}

/** Offers `text` as a file download, built in the page (no request is made). */
export function downloadText(filename: string, text: string): void {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Monospace output in the site's code-block style, with optional copy and download. */
export function Output({
  label,
  value,
  copyable = true,
  downloadName,
  wrap = false,
  maxHeight,
}: {
  label: string;
  value: string;
  copyable?: boolean;
  downloadName?: string;
  wrap?: boolean;
  maxHeight?: string;
}) {
  const { copied, copy } = useCopy();
  return (
    <figure className={styles.output}>
      <figcaption className={styles.outputHead}>
        <span>{label}</span>
        <span className={styles.outputActions}>
          {copyable ? (
            <button type="button" className={styles.outputButton} onClick={() => copy(value)}>
              {copied ? "Copied" : "Copy"}
            </button>
          ) : null}
          {downloadName ? (
            <button type="button" className={styles.outputButton} onClick={() => downloadText(downloadName, value)}>
              Download
            </button>
          ) : null}
          <span className={styles.srOnly} role="status">
            {copied ? "Copied to the clipboard" : ""}
          </span>
        </span>
      </figcaption>
      <pre className={clsx(styles.outputBody, wrap && styles.outputWrap)} style={maxHeight ? { maxHeight } : undefined} tabIndex={0}>
        {value}
      </pre>
    </figure>
  );
}
