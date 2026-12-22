/**
 * The Config lab: a guided .env generator and a start-up checker. Secrets are made here with
 * crypto.getRandomValues and live only in this component's memory: never in storage, the URL
 * or the console, and never in a finding.
 */
import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import Link from "@docusaurus/Link";
import { Button, Field, Lab, Output, Panel, Segmented, Select, Status, TextInput, Toggle, downloadText, useCopy } from "../kit";
import { checkEnv, type Component, type Report, type Run } from "./checks";
import { maskEnvText, parseEnv } from "./envFile";
import { envExampleText } from "./envExample";
import { DEFAULT_ANSWERS, generateEnv, makeSecrets, type Answers, type FieldName } from "./generator";
import styles from "./config.module.css";

const SOURCE = "https://github.com/Dossiermd/dossiermd-core/blob/main/";
const PART: Record<Component, string> = { api: "API", worker: "Worker", kms: "Key service" };
const RUNS: readonly { value: Run; label: string }[] = [
  { value: "compose", label: "Docker Compose" },
  { value: "compose-local", label: "Compose, key in the API" },
  { value: "direct", label: "Without Compose" },
];

export default function ConfigLab() {
  const [resetKey, setResetKey] = useState(0);
  return (
    <Lab
      title="Config lab"
      summary="Answer a few questions to get a complete .env with new secrets. Then check it, or paste your own, against the checks the server runs when it starts."
      onReset={() => setResetKey((k) => k + 1)}
    >
      {() => <ConfigLabBody key={resetKey} />}
    </Lab>
  );
}

function ConfigLabBody() {
  const template = useMemo(() => envExampleText(), []);
  const templateValues = useMemo(() => parseEnv(template).values, [template]);
  const [answers, setAnswers] = useState<Answers>(DEFAULT_ANSWERS);
  const [secrets, setSecrets] = useState(() => makeSecrets());
  const generated = useMemo(() => generateEnv(template, answers, secrets), [template, answers, secrets]);
  const generatedReport = useMemo(
    () => checkEnv(parseEnv(generated.text).values, { run: generated.run, template: templateValues }),
    [generated, templateValues],
  );
  const set = <K extends FieldName>(key: K, value: Answers[K]) => setAnswers((a) => ({ ...a, [key]: value }));

  return (
    <>
      <Questions answers={answers} set={set} errors={generated.errors} />
      <GeneratedFile
        text={generated.text}
        override={generated.override}
        hasErrors={Object.keys(generated.errors).length > 0}
        report={generatedReport}
        answers={answers}
        onNewSecrets={() => setSecrets(makeSecrets())}
      />
      <Checker generatedText={generated.text} generatedRun={generated.run} templateValues={templateValues} />
    </>
  );
}

// --- 1. the questions --------------------------------------------------------------------------

function Questions({
  answers: a,
  set,
  errors,
}: {
  answers: Answers;
  set: <K extends FieldName>(key: K, value: Answers[K]) => void;
  errors: Partial<Record<FieldName, string>>;
}) {
  // A field the reader has not visited yet states what it needs as a plain note; the red
  // error waits until they leave the field, so the page does not open on a list of errors.
  const [touched, setTouched] = useState<Partial<Record<FieldName, boolean>>>({});
  const text = (key: FieldName, label: string, hint?: ReactNode, extra?: { type?: string; placeholder?: string; inputMode?: "numeric" }) => (
    <Field label={label} hint={errors[key] && !touched[key] ? errors[key] : hint} error={touched[key] ? errors[key] : undefined}>
      {({ id, describedBy, invalid }) => (
        <TextInput
          id={id}
          aria-describedby={describedBy}
          aria-invalid={invalid}
          value={a[key] as string}
          onChange={(e) => set(key, e.target.value as Answers[typeof key])}
          onBlur={() => setTouched((t) => (t[key] ? t : { ...t, [key]: true }))}
          mono={key !== "controller"}
          {...extra}
        />
      )}
    </Field>
  );
  const server = a.purpose === "server";
  return (
    <Panel title="1. Your installation" hint="Every answer changes the file below at once.">
      <div className={styles.stack}>
        <Segmented
          label="What is this installation for?"
          value={a.purpose}
          onChange={(v) => set("purpose", v)}
          options={[
            { value: "server", label: "A server, for real use" },
            { value: "local", label: "This computer, to try it" },
          ]}
        />
        {server ? (
          <>
            <fieldset className={styles.group}>
              <legend>Access</legend>
              <Segmented
                label="Who can open the web app?"
                value={a.access}
                onChange={(v) => set("access", v)}
                options={[
                  { value: "private", label: "Only my home network or VPN" },
                  { value: "internet", label: "Anyone on the internet" },
                ]}
              />
              {a.access === "private" ? (
                <>
                  {text("privateAddress", "The server's private address", undefined, { placeholder: "192.168.1.20" })}
                  <p className={styles.note}>
                    On a rented server, use its VPN address, not the one the provider gave it. The server signs its own certificates, so each
                    device must trust its root certificate.
                  </p>
                </>
              ) : (
                <div className={styles.warning} role="alert">
                  <Status tone="warn">We strongly advise against this</Status>
                  <p>
                    Anyone can then try the sign-in page of a server that holds your family's health records, and use any fault found in it.{" "}
                    <Link to="/how-to/self-hosting/keep-your-installation-private">Keep your installation private</Link> shows how a VPN gives
                    your family the same access from anywhere.
                  </p>
                </div>
              )}
            </fieldset>
            <fieldset className={styles.group}>
              <legend>Addresses</legend>
              <div className={styles.grid}>
                {text("appAddress", "Web app address", "Where your family opens DossierMD.")}
                {text("consoleAddress", "Operator console address", "A different host, for the people who run the installation.")}
              </div>
              <p className={styles.note}>
                The API needs no address of its own. As in the install guide, the proxy serves it under <code>/api</code> on both hosts.
              </p>
              {text("installName", "Installation name", "A short name such as home: lowercase letters, digits and hyphens. It goes into the sign-in token settings.")}
            </fieldset>
            <fieldset className={styles.group}>
              <legend>Master key</legend>
              <Segmented
                label="Where does the master key live?"
                value={a.keyBackend}
                onChange={(v) => set("keyBackend", v)}
                options={[
                  { value: "service", label: "Key service container (recommended)" },
                  { value: "local", label: "In the API process" },
                ]}
              />
              <p className={styles.note}>
                {a.keyBackend === "service"
                  ? "Docker Compose already runs the key service. Only its container reads the master key; the API and the worker get tokens that let them ask it to wrap and unwrap keys."
                  : "The API and the worker hold the master key, in the same process that reads uploaded files. Production refuses this unless you accept the risk, so the file sets DM_ALLOW_LOCAL_KMS_IN_PROD=true, and you also need the Compose override shown below the file."}
              </p>
            </fieldset>
            <fieldset className={styles.group}>
              <legend>Email</legend>
              <Segmented
                label="Can this server send email?"
                value={a.email}
                onChange={(v) => set("email", v)}
                options={[
                  { value: "smtp", label: "Yes, through SMTP" },
                  { value: "none", label: "No email server" },
                ]}
              />
              {a.email === "smtp" ? (
                <div className={styles.grid}>
                  {text("smtpHost", "SMTP host", undefined, { placeholder: "smtp.example.com" })}
                  {text("smtpPort", "SMTP port", "Usually 587.", { inputMode: "numeric" })}
                  {text("smtpUser", "SMTP user name")}
                  {text("smtpPassword", "SMTP password", "Hidden in the file below until you choose to show it.", { type: "password" })}
                  {text("emailFrom", "Send email from", undefined, { placeholder: "dossiermd@example.com" })}
                </div>
              ) : (
                <p className={styles.note}>
                  The file sets <code>DM_EMAIL_BACKEND=console</code>, <code>DM_EMAIL_VERIFICATION=false</code> and{" "}
                  <code>DM_SIGNUP_MODE=invite</code>. Only people you invite can sign up, without an email code, and invitation and
                  password-reset links appear only in the API log.
                </p>
              )}
            </fieldset>
            <fieldset className={styles.group}>
              <legend>The terms new accounts accept</legend>
              <p className={styles.note}>
                Optional. You are the data controller of your own installation. Left empty, new accounts accept the defaults, which name the
                hosted service.
              </p>
              <div className={styles.grid}>
                {text("controller", "Who is responsible for the data", undefined, { placeholder: "Your name or your family's" })}
                {text("termsUrl", "Terms address", undefined, { placeholder: "https://example.com/terms" })}
                {text("privacyUrl", "Privacy policy address", undefined, { placeholder: "https://example.com/privacy" })}
              </div>
            </fieldset>
          </>
        ) : (
          <p className={styles.note}>
            The file is what <code>python3 scripts/make_env.py --dev</code> writes: <code>.env.example</code> with the master key and six secrets filled in. It also sets{" "}
            <code>DM_SESSION_MODE=enforce</code>, because the web app cannot sign anyone in with <code>prepare</code>.
          </p>
        )}
        <fieldset className={styles.group}>
          <legend>Optional features</legend>
          <Toggle
            label="Malware scanning"
            hint="Runs the bundled ClamAV container and scans every stored file before anyone can open it. Needs a gigabyte or more of spare memory."
            checked={a.malwareScanning}
            onChange={(v) => set("malwareScanning", v)}
          />
          <Toggle
            label="Meal estimates from photos"
            hint="Names the local vision model qwen2.5vl:3b. You still download it and save the provider in the console, as listed below the file."
            checked={a.mealPhotos}
            onChange={(v) => set("mealPhotos", v)}
          />
          <p className={styles.note}>
            Email in (forwarding mail into DossierMD) needs a mailbox and a written statement about who processes the mail, so this lab
            leaves it to its own guide, <Link to="/how-to/self-hosting/enable-email-in">Accept forwarded email</Link>.
          </p>
        </fieldset>
        <Toggle
          label="Keep the explanations from .env.example"
          hint="Off writes only the settings."
          checked={a.keepComments}
          onChange={(v) => set("keepComments", v)}
        />
      </div>
    </Panel>
  );
}

// --- 2. the generated file ---------------------------------------------------------------------

function GeneratedFile({
  text,
  override,
  hasErrors,
  report,
  answers,
  onNewSecrets,
}: {
  text: string;
  override: string | null;
  hasErrors: boolean;
  report: Report;
  answers: Answers;
  onNewSecrets: () => void;
}) {
  const [show, setShow] = useState(false);
  const { copied, copy } = useCopy();
  const server = answers.purpose === "server";
  const passes = report.findings.length === 0;
  return (
    <Panel
      title="2. Your .env"
      hint="Built from the .env.example in the repository when this site was built, with your answers applied."
      tone="focus"
      actions={
        <>
          <Button variant="ghost" aria-pressed={show} onClick={() => setShow((s) => !s)}>
            {show ? "Hide secrets" : "Show secrets"}
          </Button>
          <Button variant="ghost" onClick={onNewSecrets}>
            Make new secrets
          </Button>
          <Button variant="secondary" disabled={hasErrors} onClick={() => copy(text)}>
            {copied ? "Copied" : "Copy"}
          </Button>
          <Button variant="primary" disabled={hasErrors} onClick={() => downloadText("dossiermd.env", text)}>
            Download
          </Button>
        </>
      }
    >
      <div className={styles.stack}>
        <p className={styles.lead}>
          <Status tone="info">Made in this page</Status> The secrets come from your browser's random number generator (
          <code>crypto.getRandomValues</code>). This page sends nothing and stores nothing: they exist only in this tab until you copy or
          download the file, and closing the tab or selecting <strong>Make new secrets</strong> discards them.
        </p>
        <div className={styles.warning} role="note">
          <Status tone="warn">Keep the master key safe</Status>
          <p>
            <code>DM_MASTER_KEY</code> wraps every family's data key. If you lose it, the database and every database dump become
            unreadable. Store a copy in a password manager or on paper, away from the server, before anyone adds real data.
          </p>
        </div>
        {hasErrors ? (
          <p className={styles.errorLine}>
            <Status tone="warn">Answer needed</Status> Some answers above still need a value. Copy and Download wait until then.
          </p>
        ) : (
          <p className={styles.lead}>
            {passes ? (
              <Status tone="ok">Passes the checks in this lab</Status>
            ) : (
              <Status tone="fail">{`${report.findings.length} ${report.findings.length === 1 ? "problem" : "problems"}`}</Status>
            )}{" "}
            {passes ? "Section 3 below shows the details and anything worth knowing." : "Section 3 below lists them."}
          </p>
        )}
        <Output label={show ? ".env" : ".env (secrets hidden)"} value={show ? text : maskEnvText(text)} copyable={false} maxHeight="28rem" />
        <span className={styles.srOnly} role="status">
          {copied ? "Copied the file to the clipboard" : ""}
        </span>
        <p className={styles.note}>
          Save it as <code>.env</code> in the repository folder (the download is named <code>dossiermd.env</code>; rename it).
          {server ? (
            <>
              {" "}
              On the server, run <code>chmod 600 .env</code> so only you can read it.
            </>
          ) : null}
        </p>
        {override ? (
          <>
            <p className={styles.note}>
              Add this to <code>docker-compose.override.yml</code>, beside what the install guide puts there. It stops the key service from
              starting and gives the master key to the API and the worker.
            </p>
            <Output label="docker-compose.override.yml (addition)" value={override} />
          </>
        ) : null}
        <NextSteps answers={answers} />
        <details className={styles.details}>
          <summary>Make the secrets on your server instead</summary>
          <p className={styles.note}>
            These commands produce the same formats. Run the token command once for each of <code>DM_JWT_SECRET</code>,{" "}
            <code>DM_KMS_SERVICE_TOKEN</code>, <code>DM_KMS_WORKER_TOKEN</code>, <code>DM_KMS_PROBE_TOKEN</code>,{" "}
            <code>DM_AI_SERVICE_TOKEN</code> and <code>DM_POSTGRES_PASSWORD</code>; all six must differ.
            {server ? null : (
              <>
                {" "}
                On your own computer, <code>python3 scripts/make_env.py --dev</code> does all of this in one step.
              </>
            )}
          </p>
          <Output
            label="bash"
            value={[
              "# DM_MASTER_KEY: 32 random bytes, base64",
              'python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"',
              "",
              "# DM_JWT_SECRET, DM_POSTGRES_PASSWORD and each DM_KMS_*_TOKEN: 48 random bytes, URL-safe base64",
              'python3 -c "import secrets;print(secrets.token_urlsafe(48))"',
              "",
              "# DM_AUTH_DEPLOYMENT_EPOCH: a random UUID, set once and never changed",
              'python3 -c "import uuid;print(uuid.uuid4())"',
            ].join("\n")}
          />
        </details>
      </div>
    </Panel>
  );
}

function NextSteps({ answers: a }: { answers: Answers }) {
  const steps: ReactNode[] = [];
  if (a.purpose === "local") {
    steps.push(
      <>
        Run <code>docker compose up --build</code>, then follow <Link to="/tutorials/run-locally">Run DossierMD on your computer</Link> from
        its section Start the stack.
      </>,
    );
  } else {
    steps.push(
      <>
        Continue <Link to="/how-to/self-hosting/install-on-a-server">Install DossierMD on a server</Link> from step 3: build the apps,
        write the Caddyfile and the Compose override, then run the migrations.
      </>,
    );
  }
  if (a.malwareScanning) steps.push(<>After the start, wait until <code>docker compose ps clamav</code> shows <code>(healthy)</code>. The first start loads the signatures.</>);
  if (a.mealPhotos) {
    steps.push(
      <>
        Download the models with <code>docker compose --profile setup run --rm ollama-pull</code>, run <code>docker compose up -d ai</code>,
        then save <code>http://ollama:11434/v1</code> in the console under Data sources, AI assistant.
      </>,
    );
  }
  return (
    <div>
      <p className={styles.subhead}>Next steps</p>
      <ol className={styles.steps}>
        {steps.map((s, i) => (
          <li key={i}>{s}</li>
        ))}
      </ol>
    </div>
  );
}

// --- 3. the checker ----------------------------------------------------------------------------

function Checker({ generatedText, generatedRun, templateValues }: { generatedText: string; generatedRun: Run; templateValues: Record<string, string> }) {
  const [follow, setFollow] = useState(true);
  const [ownText, setOwnText] = useState("");
  const [editing, setEditing] = useState(false);
  const [run, setRun] = useState<Run>(generatedRun);
  const [environment, setEnvironment] = useState("");
  useEffect(() => {
    if (follow) setRun(generatedRun);
  }, [follow, generatedRun]);
  const text = follow ? generatedText : ownText;
  const parsed = useMemo(() => parseEnv(text), [text]);
  const report = useMemo(
    () => checkEnv(parsed.values, { run, environment: environment || undefined, template: templateValues }),
    [parsed, run, environment, templateValues],
  );
  const empty = !text.trim();
  const fileEnvironment = parsed.values.DM_ENVIRONMENT ?? "development";

  const edit = (value: string) => {
    setFollow(false);
    setOwnText(value);
  };

  return (
    <Panel
      title="3. Check a .env"
      hint="It holds the file from section 2 until you change it. Paste your own to see what the server would refuse."
      actions={
        <>
          <Button variant="ghost" aria-pressed={editing} onClick={() => setEditing((e) => !e)}>
            {editing ? "Hide values" : "Show and edit"}
          </Button>
          <Button variant="ghost" disabled={follow} onClick={() => setFollow(true)}>
            Use the generated file
          </Button>
          <Button
            variant="ghost"
            onClick={() => {
              edit("");
              setEditing(true);
            }}
          >
            Clear
          </Button>
        </>
      }
    >
      <div className={styles.stack}>
        <div className={styles.grid}>
          <Segmented<Run> label="How is it run?" options={RUNS} value={run} onChange={setRun} />
          <Field label="Check as" hint="DM_ENVIRONMENT decides which checks run.">
            {({ id, describedBy }) => (
              <Select id={id} aria-describedby={describedBy} value={environment} onChange={(e) => setEnvironment(e.target.value)}>
                <option value="">The file's DM_ENVIRONMENT ({fileEnvironment || "empty"})</option>
                <option value="production">production</option>
                <option value="staging">staging</option>
                <option value="development">development</option>
              </Select>
            )}
          </Field>
        </div>
        <p className={styles.note}>{RUN_NOTES[run]}</p>
        {editing ? (
          <Field label=".env to check" hint="Values are shown while you edit. Nothing you type leaves this page.">
            {({ id, describedBy }) => (
              <textarea
                id={id}
                aria-describedby={describedBy}
                className={styles.editor}
                value={text}
                onChange={(e) => edit(e.target.value)}
                spellCheck={false}
                autoComplete="off"
                autoCapitalize="off"
                autoCorrect="off"
                rows={14}
                placeholder="Paste your .env here."
              />
            )}
          </Field>
        ) : (
          <Output label={follow ? "Checking the generated file (secrets hidden)" : "Checking your file (secrets hidden)"} value={empty ? "(empty)" : maskEnvText(text)} copyable={false} maxHeight="14rem" />
        )}
        <Results report={report} parsed={parsed} empty={empty} />
        <p className={styles.note}>
          The server's own start-up check is the authority: <a href={`${SOURCE}app/config.py#L1029`}>validate_for_production</a> and the
          settings loader in <a href={`${SOURCE}app/config.py`}>app/config.py</a>, the API's start-up in{" "}
          <a href={`${SOURCE}app/main.py`}>app/main.py</a> and the key service's checks in <a href={`${SOURCE}kms/main.py`}>kms/main.py</a>.
          This lab re-implements the checks listed on this page, and a test runs the same cases through that code.
        </p>
      </div>
    </Panel>
  );
}

const RUN_NOTES: Record<Run, string> = {
  compose:
    "As the guides run it: the API and the worker read .env, then docker-compose.yml fixes some values on top (the key service backend, the database and Redis addresses), and the key service container gets only its own settings.",
  "compose-local":
    "Compose with the override from the KMS sidecar guide: the API and the worker hold the master key, and no key service container runs.",
  direct: "The API reads the file as it is, with nothing changed on top, as when you run uvicorn on your own machine.",
};

function Results({ report, parsed, empty }: { report: Report; parsed: ReturnType<typeof parseEnv>; empty: boolean }) {
  const count = report.findings.length;
  const summary = empty
    ? "Nothing to check yet."
    : count === 0
      ? `No start-up problems found, checking as ${report.environment || "development"}.`
      : `${count} ${count === 1 ? "problem" : "problems"} would stop the start-up, checking as ${report.environment || "development"}.`;
  const groups = (["api", "worker", "kms"] as const).map((c) => [c, report.findings.filter((f) => f.component === c)] as const).filter(([, f]) => f.length);
  return (
    <div className={styles.results}>
      <p className={styles.summary} role="status" aria-live="polite">
        {empty ? <Status tone="info">Empty</Status> : count === 0 ? <Status tone="ok">Starts</Status> : <Status tone="fail">Refused</Status>} {summary}
      </p>
      {groups.length ? (
        <>
          <p className={styles.note}>
            Each part stops at its first round of problems: loading the settings, then the production check, then the readiness token and
            the master key. The key service stops at its first problem. Fix these and the checker shows what comes next, as the server
            would.
          </p>
          {groups.map(([component, findings]) => (
            <section key={component} className={styles.group} aria-label={`${PART[component]} problems`}>
              <h4 className={styles.groupTitle}>{PART[component]}</h4>
              <ul className={styles.findings}>
                {findings.map((f, i) => (
                  <li key={i} className={styles.finding}>
                    <div className={styles.findingHead}>
                      <Status tone="fail">Refused</Status>
                      <code>{f.fileSetting ?? f.setting}</code>
                      {f.fileSetting ? <span className={styles.muted}>(the worker's {f.setting})</span> : null}
                    </div>
                    <p>
                      <code>{f.setting}</code> {f.reason}
                    </p>
                    <p className={styles.fix}>
                      <span className={styles.fixLabel}>Fix:</span> {f.fix}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </>
      ) : null}
      {report.console && !empty ? (
        <section className={styles.group} aria-label="Operator sign-in">
          <h4 className={styles.groupTitle}>Operator console sign-in</h4>
          {report.console.ok ? (
            <p>
              <Status tone="ok">Works</Status> The console's address, browser origin and passkey host agree.
            </p>
          ) : (
            <>
              <p>
                <Status tone="warn">Would fail</Status> The API starts, but the console cannot sign anyone in: the API answers{" "}
                <code>operator_signin_unavailable</code>.
              </p>
              <ul className={styles.plain}>
                {report.console.problems.map((p, i) => (
                  <li key={i}>
                    <code>{p.setting}</code> {p.reason}
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      ) : null}
      {!empty && (report.notes.length || parsed.duplicates.length || parsed.badLines.length) ? (
        <section className={styles.group} aria-label="Worth knowing">
          <h4 className={styles.groupTitle}>Worth knowing</h4>
          <ul className={styles.plain}>
            {report.notes.map((n, i) => (
              <li key={`n${i}`}>
                <Status tone={n.tone}>{n.tone === "warn" ? "Check" : "Note"}</Status> {n.setting ? <code>{n.setting}</code> : null} {n.text}
              </li>
            ))}
            {parsed.duplicates.map((d) => (
              <li key={`d${d.key}`}>
                <Status tone="info">Note</Status> <code>{d.key}</code> is set on lines {d.lines.join(", ")}. The last one counts.
              </li>
            ))}
            {parsed.badLines.length ? (
              <li>
                <Status tone="warn">Check</Status> {parsed.badLines.length === 1 ? "Line" : "Lines"} {parsed.badLines.join(", ")}{" "}
                {parsed.badLines.length === 1 ? "is" : "are"} not a comment or a <code>KEY=value</code> setting, so{" "}
                {parsed.badLines.length === 1 ? "it is" : "they are"} ignored here.
              </li>
            ) : null}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
