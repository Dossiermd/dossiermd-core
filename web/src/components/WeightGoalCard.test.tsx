import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { Measurement, Member } from "@/lib/types";
import { WeightGoalCard } from "./WeightGoalCard";
vi.mock("@/lib/roles",()=>({useUnitRole:()=>({canEdit:true})}));
vi.mock("@/providers/AuthProvider",()=>({useAuth:()=>({user:{is_demo:false}})}));
afterEach(cleanup);
it("withholds a reached-goal conclusion when the latest unit is unsupported",()=>{
  const qc=new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity}}});
  qc.setQueryData(["weight-goal","f","m"],{target_value:70,unit:"kg",start_value:80});
  render(<QueryClientProvider client={qc}><WeightGoalCard familyId="f" member={{id:"m"} as Member} series={[{metric_type:"weight",value:70,unit:"legacy-unit",measured_at:"2026-10-01"} as Measurement]} seriesUnit="kg" /></QueryClientProvider>);
  expect(screen.getByText("— kg")).toBeTruthy();
  expect(screen.queryByText(/goal reached/)).toBeNull();
  expect(screen.queryByRole("progressbar")).toBeNull();
});

it("body_growth_and_weight_goal_use_canonical_inputs: goal preserves declared inputs and rejects excluded latest",()=>{
 const qc=new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity}}});qc.setQueryData(["weight-goal","f","m"],{target_value:60,unit:"kg",start_value:80});
 const first={id:"good",metric_type:"weight",value:154.3235835294143,unit:"lb",measured_at:"2026-10-01",canonical_value:70,canonical_unit:"kg",canonical_status:"ready",canonical_version:1} as Measurement;
 const card=(series:Measurement[])=><QueryClientProvider client={qc}><WeightGoalCard familyId="f" member={{id:"m"} as Member} series={series} seriesUnit="kg" /></QueryClientProvider>;
 const view=render(card([first]));expect(screen.getByText("70.0 kg")).toBeTruthy();expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("50");
 view.rerender(card([first,{...first,id:"excluded",value:99999,unit:"kg",measured_at:"2026-10-02",canonical_value:null,canonical_unit:null,canonical_status:"unconvertible"}]));
 expect(screen.getByText("— kg")).toBeTruthy();expect(screen.queryByRole("progressbar")).toBeNull();expect(screen.getByText(/1 excluded from calculations/)).toBeTruthy();
});

// DECIMAL_FORM_CASE D17.target
it.each(["kg", "lb"])("commaAndDotReachTheRealSave and malformedNonblankBlocksTheRealSave (%s)", async unit => {
  const { api } = await import("@/lib/api");
  const save = vi.spyOn(api, "putWeightGoal").mockResolvedValue({} as never);
  const range = vi.spyOn(api, "setMetricRange").mockResolvedValue({} as never);
  vi.spyOn(api, "listMetricRanges").mockResolvedValue([]);
  const qc = new QueryClient({defaultOptions:{queries:{retry:false,staleTime:Infinity}}});
  vi.spyOn(qc, "invalidateQueries").mockResolvedValue();
  qc.setQueryData(["weight-goal", "f", "m"], {target_value: 1e-7, unit, start_value:80});
  render(<QueryClientProvider client={qc}><WeightGoalCard familyId="f" member={{id:"m"} as Member} series={[]} seriesUnit={unit} /></QueryClientProvider>);
  fireEvent.click(screen.getByText("Edit goal"));
  const field = screen.getByLabelText("Target weight") as HTMLInputElement;
  expect(field.value).toBe("0.0000001");
  fireEvent.change(field,{target:{value:"1e3"}}); fireEvent.submit(field.closest("form")!);
  expect(save).not.toHaveBeenCalled(); expect(range).not.toHaveBeenCalled();
  fireEvent.change(field,{target:{value:"76,2"}}); fireEvent.submit(field.closest("form")!);
  await waitFor(() => expect(range).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][2]).toEqual(expect.objectContaining({target_value:76.2,unit}));
  expect(range.mock.calls[0][1]).toEqual(expect.objectContaining({target:76.2,unit}));
  vi.restoreAllMocks();
});
