// Writes that have no page test of their own: each reads its open view again once, not twice.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, it, vi } from "vitest";
import { api } from "@/lib/api";
import { AuthContext } from "@/providers/AuthProvider";
import { watchOneRefetch } from "@/test/ownEcho";
import { demoMe } from "../../.storybook/withApp";
import { FavoriteMetricButton } from "./FavoriteMetricButton";
import { useNotificationActions } from "./NotificationsBell";

let qc: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={qc}>
    <AuthContext.Provider value={{ user: demoMe, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
      {children}
    </AuthContext.Provider>
  </QueryClientProvider>
);
beforeEach(() => { qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("snoozing a notification", async () => {
  vi.spyOn(api, "snoozeNotification").mockResolvedValue(undefined);
  const onceOnly = watchOneRefetch(qc, "f1", "notifications");
  const { result } = renderHook(() => useNotificationActions("f1"), { wrapper });
  await act(() => result.current.snooze.mutateAsync({ id: "n1", minutes: 60 }));
  await onceOnly();
});

it("pinning a metric", async () => {
  vi.spyOn(api, "favoriteMetric").mockResolvedValue(null);
  const onceOnly = watchOneRefetch(qc, "f1", "metric-ranges");
  render(<FavoriteMetricButton familyId="f1" memberId="m1" metricType="weight" favorite={false} />, { wrapper });
  fireEvent.click(screen.getByRole("button", { name: "Pin to sparklines" }));
  await onceOnly();
});
