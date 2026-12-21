/**
 * The app: one router built from the section registry, wrapped in the three pieces of state
 * every section may read (who is selected, the export-time unit system, whether hidden
 * sections are revealed).
 *
 * **Hash routing, always.** An archive is opened from `file://` where there is no server to
 * rewrite paths — `/measurements` would be a missing file on someone's disk. Every address
 * in this app is `…/index.html#/…`, which also means a link a reader bookmarks or emails
 * still works.
 */
import { createHashRouter, RouterProvider, type RouteObject } from "react-router-dom";
import { useBoot, useBootState } from "~/data/hooks";
import { MemberScopeProvider } from "~/data/scope";
import { SECTIONS, type SectionDef } from "~/registry";
import { ArchiveUnavailable, NotFound, RouteError } from "~/shell/Fallbacks";
import { FlagGate } from "~/shell/FlagGate";
import { IncompleteNotice } from "~/shell/IncompleteNotice";
import { RevealProvider } from "~/shell/reveal";
import { Shell } from "~/shell/Shell";
import { UnitSystemProvider } from "~/shell/units";

/** The route tree: the shell holds every section, and catches whatever a section throws.
 *  Every flagged section is wrapped ONCE here, so a page the export-time snapshot hid can
 *  never render straight from a bookmark without saying so (see `shell/FlagGate`). */
export function viewerRoutes(sections: SectionDef[] = SECTIONS): RouteObject[] {
  const gated = (section: SectionDef) => (
    <FlagGate flag={section.flag} label={section.label}>
      {/* A report names the parts it couldn't read among those the reader chose. */}
      <IncompleteNotice datasets={section.id === "report" ? [] : section.datasets} />
      {section.element()}
    </FlagGate>
  );
  return [
    {
      path: "/",
      element: <Shell />,
      errorElement: <RouteError />,
      children: [
        ...sections.map((section) =>
          section.path === "/"
            ? { index: true as const, element: gated(section) }
            : { path: section.path, element: gated(section) },
        ),
        { path: "*", element: <NotFound sections={sections} /> },
      ],
    },
  ];
}

// Created once, at module scope, as React Router intends: the router owns the history
// subscription, and re-creating it on a render would drop it.
const router = createHashRouter(viewerRoutes());

export function App() {
  const bootState = useBootState();
  const boot = useBoot();
  if (bootState.status !== "ready") return <ArchiveUnavailable state={bootState} />;
  return (
    <UnitSystemProvider value={boot?.viewer_context?.user.unit_system ?? null}>
      <RevealProvider>
        <MemberScopeProvider>
          <RouterProvider router={router} />
        </MemberScopeProvider>
      </RevealProvider>
    </UnitSystemProvider>
  );
}
