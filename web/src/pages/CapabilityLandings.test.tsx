import { vi } from "vitest";
vi.unmock("@/lib/api");
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { isValidElement, type ReactElement } from "react";
import { matchRoutes, MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import { APP_ROUTES } from "@/App";
import { LEGACY_LINK_RETIRED } from "@/lib/authMessages";
import { CAPABILITY_LANDINGS, captureCapability, type CapturedCapability } from "@/lib/capabilityTransport";
import { AuthContext } from "@/providers/AuthProvider";
import { dropCapability, landOn } from "@/test/capability";
import { ConfirmSenderPage } from "./ConfirmSenderPage";
import { ResetPasswordPage } from "./ResetPasswordPage";
import { IntakeFillPage } from "./IntakeFillPage";
import { ReportPage } from "./ReportPage";
import { SharedDocumentPage } from "./SharedDocumentPage";
import { CAPABILITY_LOST_MEMORY } from "@/lib/capabilityTransport";

afterEach(() => { cleanup(); dropCapability(); vi.restoreAllMocks(); });

const names = (value: unknown): string[] => {
  if (!isValidElement(value)) return [];
  const node = value as ReactElement<{ children?: unknown }>;
  const children = Array.isArray(node.props.children) ? node.props.children : [node.props.children];
  return [(node.type as { name?: string }).name ?? String(node.type), ...children.flatMap(names)];
};

const PAGES: Record<string, string> = {
  invite: "AcceptInvitePage", verify_email: "VerifyEmailPage", reset: "ResetPasswordPage",
  signin: "SigninLinkPage", intake: "IntakeFillPage", report: "ReportPage", document: "SharedDocumentPage",
  sender_confirmation: "ConfirmSenderPage",
};
// The gift and support landings are hosted pages, tested beside them in the extension.
const HOSTED = ["/gift", "/contact/thread"];

it.each([
  ...Object.values(CAPABILITY_LANDINGS).filter((path) => path !== "/signin-link" && !HOSTED.includes(path)).map((path) => `${path}#token=sentinel`),
  "/login#token=sentinel",
])("%s lands on a registered tokenless route rendering its page", (url) => {
  const parsed = new URL(url, "https://app.test");
  const captured = captureCapability({ pathname: parsed.pathname, search: parsed.search, hash: parsed.hash }) as CapturedCapability;
  expect(captured.token).toBe("sentinel");
  expect(captured.cleanPath).not.toContain("sentinel");
  const matched = matchRoutes(APP_ROUTES, captured.cleanPath)!;
  expect(names(matched[matched.length - 1].route.element)).toContain(PAGES[captured.purpose!]);
});

// A retired format lands on the same tokenless route, which says the format expired
// and how to get a new link — before any data request, and with nothing opened.
it.each([
  ["/report/sentinel", ReportPage, "Ask the person who sent it to send you a new link."],
  ["/s/sentinel?pw=sentinel", SharedDocumentPage, "Ask the person who sent it to send you a new link."],
  ["/intake/sentinel", IntakeFillPage, "Ask the person who sent it to send you a new link."],
  ["/intake?token=sentinel", IntakeFillPage, "Ask the person who sent it to send you a new link."],
  ["/reset?token=sentinel", ResetPasswordPage, "Request a fresh one from"],
  ["/confirm-sender?token=sentinel", ConfirmSenderPage, "Ask the person who sent it to send you a new link."],
] as const)("the retired link %s is refused on its landing and requests nothing", async (url, Page, recovery) => {
  const fetched = vi.spyOn(globalThis, "fetch");
  const { cleanPath, open, replace } = landOn(url);
  expect(replace).toHaveBeenCalledExactlyOnceWith(null, "", cleanPath);
  expect(cleanPath).not.toContain("sentinel");
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[cleanPath]}>
    <AuthContext.Provider value={{ user: null, loading: false } as never}><Page /></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText(LEGACY_LINK_RETIRED)).toBeTruthy();
  expect(screen.getByText(recovery, { exact: false })).toBeTruthy();
  expect(open).not.toHaveBeenCalled();
  expect(fetched).not.toHaveBeenCalled();
  expect(document.body.innerHTML).not.toContain("sentinel");
});

// A landing reached with no captured link (a reload, a new tab, a fragment
// stripped by a mail client or a typed URL) says how to reopen it, never a blank page, and
// requests nothing.
it.each([
  ["/report", ReportPage],
  ["/share", SharedDocumentPage],
  ["/intake", IntakeFillPage],
  ["/confirm-sender", ConfirmSenderPage],
] as const)("%s with no captured link shows the lost-link copy and requests nothing", async (path, Page) => {
  const fetched = vi.spyOn(globalThis, "fetch");
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={[path]}>
    <AuthContext.Provider value={{ user: null, loading: false } as never}><Page /></AuthContext.Provider>
  </MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText(CAPABILITY_LOST_MEMORY)).toBeTruthy();
  expect(fetched).not.toHaveBeenCalled();
});
