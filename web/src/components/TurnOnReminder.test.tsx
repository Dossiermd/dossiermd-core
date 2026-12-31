import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import type { CalendarEvent } from "@/lib/types";
import { TurnOnReminder } from "./TurnOnReminder";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const show = (remind: boolean) => render(
  <QueryClientProvider client={new QueryClient()}>
    <TurnOnReminder familyId="f1" event={{ id: "e1", remind } as CalendarEvent} />
  </QueryClientProvider>,
);

it("turns the same reminder on again, and offers nothing for one that is on", async () => {
  const update = vi.spyOn(api, "updateEvent").mockResolvedValue({} as CalendarEvent);
  show(true);
  expect(screen.queryByRole("button")).toBeNull();
  cleanup();
  show(false);
  fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
  await waitFor(() => expect(update).toHaveBeenCalledWith("f1", "e1", { remind: true }));
});
