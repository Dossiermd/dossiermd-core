/**
 * The three ways this viewer can fail to show you something, each answered the same way:
 * say plainly what happened, and point at the folders that still hold the data.
 *
 * That last part is the whole posture of the archive — the viewer is a convenience over
 * `data/` and `documents/`, never the only way in. Nothing here reports an error anywhere:
 * there is no server to tell, and a reader who opened a folder on their own computer is
 * owed an explanation, not a spinner.
 */
import type { ReactNode } from "react";
import { Link, useRouteError } from "react-router-dom";
import { BOOT_PROTOCOL } from "~/data/contract";
import type { BootState } from "~/data/store";
import { SECTIONS, type SectionDef } from "~/registry";
import { useRouteHeading } from "./RouteFocus";

function Page({ title, children }: { title: string; children: ReactNode }) {
  // The route heading when this renders inside the shell ("Nothing at this address"); outside
  // the shell (no boot, a newer archive) there is no route focus and this is a no-op.
  const headingRef = useRouteHeading();
  return (
    <div className="mx-auto max-w-xl px-6 py-16 text-center">
      <h1 ref={headingRef} tabIndex={-1} className="font-serif text-2xl font-semibold tracking-tight">{title}</h1>
      <div className="mt-3 space-y-3 text-sm text-muted-foreground">{children}</div>
    </div>
  );
}

/** The data is still yours, and it is still right there. */
function DataIsSafe() {
  return (
    <p>
      Your data is not affected: it is stored beside this page in the archive&rsquo;s{" "}
      <code className="rounded bg-muted px-1 py-0.5 text-foreground">data/</code> and{" "}
      <code className="rounded bg-muted px-1 py-0.5 text-foreground">documents/</code> folders,
      readable without this viewer.
    </p>
  );
}

/** Boot never arrived, or came from a viewer this build doesn't understand. Rendered
 *  INSTEAD of the whole app — there is nothing to put in a shell. */
export function ArchiveUnavailable({ state }: { state: BootState }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-background text-foreground">
      {state.status === "mismatch" ? (
        <Page title="This archive was made by a newer viewer">
          <p>
            It speaks archive format {state.protocol ?? "unknown"} and this viewer speaks{" "}
            {BOOT_PROTOCOL}. Open the copy of <code>index.html</code> that shipped inside it.
          </p>
          <DataIsSafe />
        </Page>
      ) : (
        <Page title="This archive&rsquo;s viewer data didn&rsquo;t load">
          <p>
            The file that tells this page what the archive contains
            (<code>viewer/data/boot.js</code>) is missing or was not copied — most often
            because only part of the folder was unzipped, or the page was opened from inside
            the zip rather than from the unzipped folder.
          </p>
          <DataIsSafe />
        </Page>
      )}
    </main>
  );
}

/** A section threw. The router catches it here, so the rest of the archive stays usable. */
export function RouteError() {
  const error = useRouteError();
  const message = error instanceof Error ? error.message : String(error);
  return (
    <Page title="This page couldn&rsquo;t be shown">
      <p>Something in this section failed to render.</p>
      <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg bg-muted p-3 text-left text-xs text-foreground">
        {message}
      </pre>
      <DataIsSafe />
      <p>
        <Link to="/" className="font-semibold text-primary hover:underline">
          Back to the overview
        </Link>
      </p>
    </Page>
  );
}

/** An address this build has no page for — a link from a section that isn't here yet, or a
 *  hand-typed hash. Listing what IS here beats a bare 404. */
export function NotFound({ sections = SECTIONS }: { sections?: SectionDef[] }) {
  return (
    <Page title="Nothing at this address">
      <p>This viewer doesn&rsquo;t have a page for {window.location.hash || "#/"}.</p>
      <p>What this archive&rsquo;s viewer can show:</p>
      <ul className="flex flex-wrap justify-center gap-2">
        {/* A parameterised path (`/person/:id`) has no address of its own to offer. */}
        {sections
          .filter((section) => !section.path.includes(":"))
          .map((section) => (
            <li key={section.id}>
              <Link
                to={section.path}
                className="inline-flex min-h-[36px] items-center rounded-full border border-border px-3 py-1 text-xs font-medium text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {section.label}
              </Link>
            </li>
          ))}
      </ul>
      <DataIsSafe />
    </Page>
  );
}
