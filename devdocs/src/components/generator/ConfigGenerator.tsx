import { type KeyboardEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import useIsBrowser from "@docusaurus/useIsBrowser";
import {
  type Answers,
  type Field,
  type RenderedFile,
  FIELDS,
  QUESTIONS,
  countPlaceholders,
  defaultAnswers,
  fieldDefault,
  fieldError,
  matches,
  openPlaceholders,
  render,
  variables,
} from "./generator";
import styles from "./ConfigGenerator.module.css";

/**
 * The configuration generator on "Generate your configuration files". The reader answers a few
 * questions and gets the .env, the Compose override and the Caddyfile (or the rules for their
 * own proxy). Everything happens in the browser: nothing is sent anywhere, and no secret is
 * generated here. Without JavaScript it renders the files for the default answers.
 */
/** Fields start filled in with their default, except the ones that follow the web app address. */
function initialInputs(): Record<string, string> {
  return Object.fromEntries(
    FIELDS.filter((f) => !f.derive && !f.default.startsWith("<")).map((f) => [f.id, f.default]),
  );
}

export default function ConfigGenerator(): ReactNode {
  const isBrowser = useIsBrowser();
  const [answers, setAnswers] = useState<Answers>(defaultAnswers);
  const [inputs, setInputs] = useState<Record<string, string>>(initialInputs);
  const vars = useMemo(() => variables(inputs), [inputs]);
  const files = useMemo(() => render(answers, vars), [answers, vars]);
  const [announcement, setAnnouncement] = useState("");

  const groupFields = (ids: string[]) => FIELDS.filter((f) => ids.includes(f.id));
  const fieldsFor = (questionId: string) =>
    FIELDS.filter((f) => f.when && Object.keys(f.when).includes(questionId));

  const fieldInput = (field: Field) =>
    matches(field.when, answers) ? (
      <TextField
        key={field.id}
        field={field}
        value={inputs[field.id] ?? ""}
        placeholder={fieldDefault(field, vars.appHost)}
        error={fieldError(field, inputs[field.id] ?? "", vars)}
        onChange={(value) => setInputs((prev) => ({ ...prev, [field.id]: value }))}
      />
    ) : null;

  return (
    <div className={styles.generator}>
      <div className={styles.layout}>
        <form className={styles.questions} aria-label="Your answers" onSubmit={(e) => e.preventDefault()}>
          <noscript>
            <p className={styles.noscript}>
              Changing the answers needs JavaScript. The files show the default answers, which are
              the ones the install guide uses.
            </p>
          </noscript>
          <fieldset className={styles.all} disabled={!isBrowser}>
            <fieldset className={styles.group}>
              <legend className={styles.legend}>Addresses</legend>
              <p className={styles.explain}>
                Two DNS names that point at the server, one for each app. Each app and its API share
                an address, so the browser makes no cross-origin calls.
              </p>
              {groupFields(["appHost", "adminHost"]).map(fieldInput)}
            </fieldset>

            {QUESTIONS.map((question) => (
              <fieldset key={question.id} className={styles.group}>
                <legend className={styles.legend}>{question.legend}</legend>
                <div className={styles.options}>
                  {question.options.map((option) => (
                    <label
                      key={option.value}
                      className={clsx(styles.option, answers[question.id] === option.value && styles.chosen)}
                    >
                      <input
                        type="radio"
                        className={styles.radio}
                        name={question.id}
                        value={option.value}
                        checked={answers[question.id] === option.value}
                        onChange={() => setAnswers((prev) => ({ ...prev, [question.id]: option.value }))}
                      />
                      <span className={styles.optionText}>
                        <span className={styles.optionLabel}>{option.label}</span>
                        <span className={styles.optionHint}>{option.hint}</span>
                      </span>
                    </label>
                  ))}
                </div>
                {fieldsFor(question.id).map(fieldInput)}
              </fieldset>
            ))}

            <fieldset className={styles.group}>
              <legend className={styles.legend}>Your terms</legend>
              <p className={styles.explain}>
                Every new account accepts these. The default consent names "the operator of this
                server", so name yourself and link to your own documents.
              </p>
              {groupFields(["controller", "termsUrl", "privacyUrl"]).map(fieldInput)}
            </fieldset>
          </fieldset>
        </form>

        <section className={styles.output} aria-label="Your files">
          {isBrowser ? (
            <FileTabs files={files} onAnnounce={setAnnouncement} />
          ) : (
            files.map((file) => (
              <div key={file.id} className={styles.file}>
                <FileBar file={file} onAnnounce={setAnnouncement} canCopy={false} />
                <Code file={file} />
              </div>
            ))
          )}
          <p className={styles.privacy}>
            This page runs entirely in your browser. It sends nothing anywhere and keeps nothing.
          </p>
        </section>
      </div>

      <Placeholders files={files} onAnnounce={setAnnouncement} canCopy={isBrowser} />
      <div className={styles.liveRegion} role="status" aria-live="polite">
        {announcement}
      </div>
    </div>
  );
}

function TextField({
  field,
  value,
  placeholder,
  error,
  onChange,
}: {
  field: Field;
  value: string;
  placeholder: string;
  error: string | null;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const hint = field.hint ?? (field.derive ? "Follows the web app address until you type your own." : null);
  const described = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ");
  return (
    <div className={styles.field}>
      <label htmlFor={id} className={styles.fieldLabel}>
        {field.label}
        {field.optional ? <span className={styles.optional}> (optional)</span> : null}
      </label>
      <input
        id={id}
        className={clsx(styles.input, error && styles.inputError)}
        type="text"
        inputMode={field.kind === "port" ? "numeric" : field.kind === "email" ? "email" : "text"}
        autoComplete="off"
        autoCapitalize="off"
        spellCheck={false}
        value={value}
        placeholder={placeholder}
        aria-invalid={error ? true : undefined}
        aria-describedby={described || undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {hint ? (
        <p id={hintId} className={styles.fieldHint}>
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className={styles.fieldError}>
          {error}
        </p>
      ) : null}
    </div>
  );
}

function FileTabs({ files, onAnnounce }: { files: RenderedFile[]; onAnnounce: (text: string) => void }) {
  const [active, setActive] = useState(0);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);
  const baseId = useId();
  const current = Math.min(active, files.length - 1);
  const file = files[current];

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const last = files.length - 1;
    const next =
      event.key === "ArrowRight" ? (current === last ? 0 : current + 1)
      : event.key === "ArrowLeft" ? (current === 0 ? last : current - 1)
      : event.key === "Home" ? 0
      : event.key === "End" ? last
      : null;
    if (next === null) return;
    event.preventDefault();
    setActive(next);
    tabs.current[next]?.focus();
  };

  return (
    <div className={styles.file}>
      <div className={styles.tabs} role="tablist" aria-label="Files" onKeyDown={onKeyDown}>
        {files.map((f, i) => {
          const open = countPlaceholders(f.text);
          return (
            <button
              key={f.id}
              ref={(el) => {
                tabs.current[i] = el;
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${i}`}
              aria-selected={i === current}
              aria-controls={`${baseId}-panel`}
              tabIndex={i === current ? 0 : -1}
              className={clsx(styles.tab, i === current && styles.tabActive)}
              onClick={() => setActive(i)}
            >
              {f.name}
              {open > 0 ? (
                <span className={styles.tabCount} aria-label={`, ${open} to fill in`}>
                  {open}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>
      <div role="tabpanel" id={`${baseId}-panel`} aria-labelledby={`${baseId}-tab-${current}`}>
        <FileBar file={file} onAnnounce={onAnnounce} canCopy showName={false} />
        <Code file={file} />
      </div>
    </div>
  );
}

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const done = document.execCommand("copy");
    area.remove();
    return done;
  }
}

function CopyButton({
  text,
  what,
  onAnnounce,
  className,
  disabled,
}: {
  text: string;
  what: string;
  onAnnounce: (text: string) => void;
  className?: string;
  disabled?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return undefined;
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => window.clearTimeout(timer);
  }, [copied]);
  return (
    <button
      type="button"
      className={clsx(styles.action, className)}
      disabled={disabled}
      aria-label={`Copy ${what}`}
      onClick={async () => {
        const ok = await copyText(text);
        setCopied(ok);
        onAnnounce(ok ? `Copied ${what}.` : `Could not copy ${what}. Select the text and copy it.`);
      }}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

function FileBar({
  file,
  onAnnounce,
  canCopy,
  showName = true,
}: {
  file: RenderedFile;
  onAnnounce: (text: string) => void;
  canCopy: boolean;
  showName?: boolean;
}) {
  // As text/plain, Chrome saves "Caddyfile" as "Caddyfile.txt"; a name with a text extension
  // keeps it. No type keeps the leading dot of ".env": browsers drop it, and the page says so.
  const type = /\.(ya?ml|txt)$/.test(file.name) ? "text/plain;charset=utf-8" : "application/octet-stream";
  const href = `data:${type},${encodeURIComponent(file.text)}`;
  return (
    <div className={styles.bar}>
      <div className={styles.barText}>
        {showName ? <span className={styles.barName}>{file.name}</span> : null}
        <span className={styles.barPath}>{file.path}</span>
      </div>
      <div className={styles.barActions}>
        {canCopy ? <CopyButton text={file.text} what={file.name} onAnnounce={onAnnounce} /> : null}
        <a className={styles.action} href={href} download={file.name} aria-label={`Download ${file.name}`}>
          Download
        </a>
      </div>
    </div>
  );
}

const PLACEHOLDER = /(<[a-z0-9 ]+>)/;

function withPlaceholders(text: string, key: string): ReactNode[] {
  return text.split(PLACEHOLDER).map((piece, i) =>
    PLACEHOLDER.test(piece) ? (
      <mark key={`${key}-${i}`} className={styles.ph}>
        {piece}
      </mark>
    ) : (
      piece
    ),
  );
}

/** A small, fixed highlighter: comments, keys and placeholders. */
function highlight(line: string, language: RenderedFile["language"], key: string): ReactNode {
  const trimmed = line.trimStart();
  if (trimmed.startsWith("#")) return <span className={styles.tComment}>{line}</span>;
  if (language === "ini") {
    const eq = line.indexOf("=");
    if (eq > 0) {
      return (
        <>
          <span className={styles.tKey}>{line.slice(0, eq)}</span>
          <span className={styles.tPunct}>=</span>
          {withPlaceholders(line.slice(eq + 1), key)}
        </>
      );
    }
  }
  if (language === "yaml") {
    const m = /^(\s*)([\w.-]+)(:)(.*)$/.exec(line);
    if (m) {
      return (
        <>
          {m[1]}
          <span className={styles.tKey}>{m[2]}</span>
          <span className={styles.tPunct}>{m[3]}</span>
          <span className={styles.tValue}>{m[4]}</span>
        </>
      );
    }
    return <span className={styles.tValue}>{line}</span>;
  }
  if (language === "caddy") {
    const m = /^(\s*)(\S+)(.*)$/.exec(line);
    if (m) {
      const isSite = m[1] === "" && m[3].trim() === "{";
      return (
        <>
          {m[1]}
          <span className={isSite ? styles.tSite : m[2].startsWith("@") ? styles.tValue : styles.tKey}>{m[2]}</span>
          {m[3]}
        </>
      );
    }
  }
  if (language === "text" && line && !line.startsWith(" ")) {
    return <span className={styles.tSite}>{line}</span>;
  }
  return withPlaceholders(line, key);
}

/** The file's text, one element per line. A line that changed with the last answer flashes once. */
function Code({ file }: { file: RenderedFile }) {
  const lines = file.text.replace(/\n$/, "").split("\n");
  const previous = useRef<{ id: string; lines: Set<string> } | null>(null);
  const before = previous.current?.id === file.id ? previous.current.lines : null;
  useEffect(() => {
    previous.current = { id: file.id, lines: new Set(lines) };
  });
  return (
    <pre className={styles.code} tabIndex={0} aria-label={`Contents of ${file.name}`}>
      <code>
        {lines.map((line, i) => {
          const fresh = before !== null && !before.has(line) && line.trim() !== "";
          return (
            <span key={`${i}:${line}`} className={clsx(styles.line, fresh && styles.fresh)}>
              {highlight(line, file.language, `${i}`)}
            </span>
          );
        })}
      </code>
    </pre>
  );
}

function Placeholders({
  files,
  onAnnounce,
  canCopy,
}: {
  files: RenderedFile[];
  onAnnounce: (text: string) => void;
  canCopy: boolean;
}) {
  const open = openPlaceholders(files);
  if (open.length === 0) return null;
  return (
    <section className={styles.fill} aria-labelledby="generator-fill">
      <h2 id="generator-fill" className={styles.fillTitle}>
        Fill in the values in angle brackets
      </h2>
      <p className={styles.fillIntro}>
        The page does not make secrets for you. Run each command on your own computer or on the
        server, and paste the result in place of the value. Until you replace the secrets, the API
        and the key service refuse to start.
      </p>
      <ul className={styles.fillList}>
        {open.map((p) => (
          <li key={p.match} className={styles.fillItem}>
            <div className={styles.fillHead}>
              <span className={styles.fillLabel}>{withPlaceholders(p.label, p.match)}</span>
              <span className={styles.fillHow}>{p.how}</span>
            </div>
            {p.command ? (
              <div className={styles.command}>
                <code className={styles.commandText}>{p.command}</code>
                {canCopy ? (
                  <CopyButton text={p.command} what="the command" onAnnounce={onAnnounce} className={styles.commandCopy} />
                ) : null}
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
