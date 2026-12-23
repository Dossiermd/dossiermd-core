import { isValidElement, type ReactElement } from "react";
import { createMemoryRouter, matchRoutes, RouterProvider } from "react-router-dom";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import * as AppModule from "./App";
import { AuthContext } from "@/providers/AuthProvider";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "@/providers/ThemeProvider";

// A lazy page has no name of its own until it loads, so note the name each one resolves to.
const pages = vi.hoisted(() => new Map<unknown, string>());
vi.mock("@/components/ErrorBoundary", async (original) => {
  const actual = await original<typeof import("@/components/ErrorBoundary")>();
  return { ...actual, lazyPage: ((load) => {
    const page = actual.lazyPage(load);
    pages.set(page, /\.(\w+)\)*;?$/.exec(String(load))?.[1] ?? "");
    return page;
  }) as typeof actual.lazyPage };
});
const routes = () => AppModule.APP_ROUTES;
afterEach(cleanup);
const names = (value: unknown): string[] => {
  if (!isValidElement(value)) return [];
  const node = value as ReactElement<{children?: unknown}>;
  const type = node.type as {name?: string};
  const lazy = pages.get(node.type);
  if (lazy) return [lazy];
  const children = Array.isArray(node.props.children) ? node.props.children : [node.props.children];
  return [type.name ?? String(node.type), ...children.flatMap(names)];
};
it.each([
  ["/help", "HelpCenter"], ["/login", "LoginRoute"], ["/report", "ReportPage"],
  ["/share", "SharedDocumentPage"], ["/intake", "IntakeFillPage"],
  ["/signin-link", "SigninLinkPage"], ["/secure-account", "SecureAccountPage"],
  ["/settings?plan=family#plan", "SettingsPage"], ["/plan", "PlanLimitsPage"],
  ["/reports/print", "ReportPrintPage"], ["/hubs/h1/print", "HubPrintPage"],
])("keeps the real route elements for %s", (path, leaf) => {
  expect(routes()).toBeDefined();
  const matched = matchRoutes(routes(), path)!;
  expect(names(matched[matched.length - 1].route.element)).toContain(leaf);
  if (["SettingsPage", "PlanLimitsPage", "ReportPrintPage", "HubPrintPage"].includes(leaf)) {
    expect(matched.flatMap(m => names(m.route.element))).toContain("ProtectedRoute");
  }
  if (leaf.endsWith("PrintPage")) expect(matched.flatMap(m => names(m.route.element))).not.toContain("AppShell");
  if (leaf === "SettingsPage") expect(matched.flatMap(m => names(m.route.element))).toContain("SettingsDraftGuard");
});
it.each(["/inbox", "/inbox/item-a", "/developer"])("keeps owned management reachable when receiving or public API is off: %s", path => {
  const matched = matchRoutes(routes(), path)!;
  const elements = matched.flatMap(m => names(m.route.element));
  expect(elements).toContain("ProtectedRoute");
  expect(elements).toContain(path.startsWith("/inbox") ? "InboxPage" : "DeveloperPage");
  expect(elements).not.toContain("RequireFlag");
});
it.each(["/digest", "/dashboard"])("keeps the legacy Home redirect %s", path => {
  expect(routes()).toBeDefined();
  const matched = matchRoutes(routes(), path)!;
  expect((matched[matched.length - 1].route.element as ReactElement<{to: string}>).props.to).toBe("/");
});
it("uses the existing protected redirect with the data router", async () => {
  expect(routes()).toBeDefined();
  const qc = new QueryClient({defaultOptions: {queries: {retry: false}}});
  const router = createMemoryRouter(routes(), {initialEntries: ["/settings?plan=family#plan"]});
  render(<QueryClientProvider client={qc}><ThemeProvider><AuthContext.Provider value={{user: null, loading: false} as never}>
    <RouterProvider router={router} />
  </AuthContext.Provider></ThemeProvider></QueryClientProvider>);
  await screen.findByLabelText("Email");
  expect(router.state.location.pathname).toBe("/login");
  router.dispose(); qc.clear();
});
it.each([["/settings", "SettingsPage"], ["/measurements", "MeasurementsPage"], ["/labs", "LabsPage"], ["/documents", "DocumentsPage"]])(
  "leaves the code of %s out of the first download", (path, page) => {
    expect(matchRoutes(routes(), path)!.flatMap((m) => names(m.route.element))).toContain(page);
    expect([...pages.values()]).toContain(page);
  });
it("shows a plain error page, never the router's stack trace, when something crashes outside the page", async () => {
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  const Crash = () => { throw new Error("secret detail"); };
  const router = createMemoryRouter([{ ...routes()[0], index: false, children: [{ path: "/", element: <Crash /> }] }]);
  render(<ThemeProvider><RouterProvider router={router} /></ThemeProvider>);
  expect(await screen.findByRole("heading", { name: "Something went wrong" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Reload" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Go home" })).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/secret detail|Unexpected Application Error|developer/);
  router.dispose(); log.mockRestore();
});
