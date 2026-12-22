/**
 * Mount one section the way the app mounts it — inside the three pieces of state every
 * section may read, at a real address.
 *
 * Sections read `useParams`, the member scope and the export-time unit system, so a test that
 * rendered the component bare would be testing something the app never runs. `path` is the
 * ROUTE PATTERN (`/measurements/:metric`) and `route` the address to visit, which is what
 * makes `useParams()` resolve.
 */
import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { bootOrNull } from "~/data/loader";
import { archiveFormatSource, initializeViewerFormat } from "~/data/format";
import { MemberScopeProvider } from "~/data/scope";
import { UnitSystemProvider, type UnitSystem } from "~/shell/units";

export function renderSection(
  element: ReactElement,
  options: { route?: string; path?: string; unitSystem?: UnitSystem } = {},
): RenderResult {
  initializeViewerFormat(archiveFormatSource(bootOrNull()));
  const route = options.route ?? "/";
  const path = options.path ?? route;
  return render(
    <UnitSystemProvider value={options.unitSystem ?? "metric"}>
      <MemberScopeProvider>
        <MemoryRouter initialEntries={[route]}>
          <Routes>
            <Route path={path} element={element} />
            {/* A section that redirects (search deep links, solo declutter) lands here, so a
                test can assert WHERE it went instead of on a blank screen. */}
            <Route path="*" element={<RouteProbe />} />
          </Routes>
        </MemoryRouter>
      </MemberScopeProvider>
    </UnitSystemProvider>,
  );
}

/** Renders the address a redirect landed on, so `getByTestId("route")` can assert it. */
function RouteProbe() {
  const { pathname, search } = useLocation();
  return <div data-testid="route">{`${pathname}${search}`}</div>;
}

/**
 * Pick who the shell is showing, BEFORE rendering — the same stored choice the picker writes
 * (`~/data/scope`). `null` is the explicit "everyone", which is a choice, not its absence.
 *
 * Member scoping is the one behaviour nearly every section shares, so the tests need to set it
 * without reaching into the provider's internals.
 */
export function showMember(id: string | null): void {
  localStorage.setItem("dmd.viewer.member", id ?? "__everyone__");
}
