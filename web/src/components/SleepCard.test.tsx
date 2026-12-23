import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { SleepCard } from "./SleepCard";
import type { Member, SleepEntry } from "@/lib/types";
import { today, addDaysIso } from "@/lib/utils";
vi.mock("@/components/WriteGate", () => ({ WriteGate: () => null }));
vi.mock("@/components/MeasurementChart", () => ({ MeasurementChart: ({ yLabel }: {
    yLabel: string;
  }) => <p>{yLabel}</p> }));
vi.mock("@/lib/api", async (original) => ({ ...await original<typeof import("@/lib/api")>(), api: { listSleep: vi.fn() } }));
function show(mixed = false, error = false) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  const rows = [480, ...(mixed ? [420, 390] : [])].map((v, i) => ({ id: `s${i}`, member_id: "p", night_of: addDaysIso(today(), -i), source: "manual", duration_min: v, duration_basis: i === 0 ? "unknown" : i === 1 ? "reported" : "device", sleep_start: "2026-07-01T23:00:00Z", sleep_end: "2026-07-02T07:00:00Z" })) as SleepEntry[];
  if (error)
    qc.setQueryDefaults(["sleep"], { queryFn: async () => { throw new Error("409 sleep_data_unreadable"); } });
  else
    qc.setQueryData(["sleep", "f", "p"], rows);
  render(<QueryClientProvider client={qc}><MemoryRouter><SleepCard familyId="f" member={{ id: "p", display_name: "Ada" } as Member}/></MemoryRouter></QueryClientProvider>);
}
it("manual-only card labels the time-in-bed fallback", () => { show(); expect(screen.getByText("Time in bed — asleep time not recorded")).toBeTruthy(); expect(screen.getByText("8h")).toBeTruthy(); expect(screen.getByText("0 eligible asleep nights · 1 timed nights")).toBeTruthy(); });
it("mixed card averages only its two eligible nights", () => { show(true); expect(screen.getByText("6h 45m")).toBeTruthy(); expect(screen.getByText(/2 eligible asleep nights/)).toBeTruthy(); expect(screen.getByText("Asleep time (hours)")).toBeTruthy(); });
