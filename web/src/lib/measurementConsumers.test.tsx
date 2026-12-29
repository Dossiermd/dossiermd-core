import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { MeasurementSparklines } from "@/components/MeasurementSparklines";
import { ReadinessCard } from "@/components/ReadinessCard";
import { AuthContext } from "@/providers/AuthProvider";
import { measurementSignals } from "./signals";
import { dailySeriesMap } from "./analytics";
import { api } from "./api";
import type { Measurement, Member, SeriesSummary } from "./types";
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: true }) }));
const at = "2026-10-16T08:00:00Z";
const row = (v: number, patch: Partial<Measurement> = {}): Measurement => ({id:String(v),member_id:"p",metric_type:"blood_glucose",custom_metric:null,value:v,value2:null,unit:"mmol/L",measured_at:at,notes:null,source:"manual",canonical_value:v,canonical_value2:null,canonical_unit:"mmol/L",canonical_status:"ready",canonical_version:1,...patch});
// The sparklines read the signed-in account (`useAuth`); no /me yet = the canonical units.
const signedOut = {user:null,loading:false,sessionUnverified:false,login:async()=>null,completeTwofa:async()=>{},loginWithPasskey:async()=>{},logout:()=>{},refreshUser:async()=>{}};
function mount(node: React.ReactNode) {
  const qc = new QueryClient({defaultOptions:{queries:{retry:false}}});
  return render(<QueryClientProvider client={qc}><MemoryRouter><AuthContext.Provider value={signedOut}>{node}</AuthContext.Provider></MemoryRouter></QueryClientProvider>);
}
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.useRealTimers();});
it("home_signals_and_daily_totals_ignore_excluded_values", async () => {
  vi.useFakeTimers({toFake:["Date"]}); vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  const rows=[row(5),row(90.091,{id:"mg",unit:"mg/dL",canonical_value:5}),row(999,{id:"excluded",measured_at:"2026-10-17T09:00:00Z",unit:"cups",canonical_status:"unconvertible",canonical_value:null})];
  vi.spyOn(api,"getMeasurementIndex").mockResolvedValue({complete:true,readings:rows});
  vi.spyOn(api,"listMetricRanges").mockResolvedValue([]);
  mount(<MeasurementSparklines familyId="f" memberId="p" />);
  expect(await screen.findByText(/Latest unavailable/)).toBeTruthy();
  // Findings come from the server's complete summary now: this one reports an excluded latest value.
  const summary={metric_type:rows[0].metric_type,custom_metric:null,unit:rows[0].unit,member_id:"p",n:2,analytics_count:2,analytics_tier:"sparse",
    complete:true,policy_version:1,canonical_version:1,excluded_unconvertible:1,latest_observation_excluded:true,
    latest:{id:"mg",measured_at:"2026-10-16T09:00:00Z",value:5,value2:null},end:"2026-10-16T09:00:00Z",resolved_range:null,percentages:null} as unknown as SeriesSummary;
  const signals=measurementSignals({members:[{id:"p",display_name:"Pat"} as Member],measurementSummaries:[summary]},()=>"Pat");
  expect(signals.some(s=>s.headline.includes("latest unavailable"))).toBe(true);
  expect(signals.some(s=>s.severity==="good")).toBe(false);
});
it("episode_factors_partition_units_and_exclude_review_rows", () => {
  const rows=[row(5),row(90.091,{unit:"mg/dL",canonical_value:5}),row(999,{canonical_status:"unconvertible"})];
  expect(dailySeriesMap(rows).get("2026-10-16")).toBe(5);
  const a=row(2,{metric_type:"other",custom_metric:"factor",unit:"A",canonical_status:"custom"});
  const b={...a,id:"B",unit:"B",value:100};
  expect(dailySeriesMap([a,b]).size).toBe(0);
  expect(dailySeriesMap([a]).get("2026-10-16")).toBe(2);
});
it("readiness_baseline_uses_only_canonical_samples", async () => {
  vi.useFakeTimers({toFake:["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  const daily=(metric: "hrv"|"resting_heart_rate", vals:number[], current:number)=>[...vals,current].map((v,i)=>row(v,{id:`${metric}-${i}`,metric_type:metric,measured_at:`2026-10-${String(6+i).padStart(2,"0")}T06:00:00Z`,unit:i%2?"beats/min":"bpm",canonical_unit:metric==="hrv"?"ms":"bpm"}));
  const hrv=daily("hrv",[48,52,49,51,50,52,48,51,49,50],50);
  const hr=daily("resting_heart_rate",[55,57,54,56,55,57,54,56,55,56],55.5);
  const rejected=hr.slice(0,-1).map(m=>({...m,id:`bad-${m.id}`,value:999,canonical_value:null,canonical_status:"unconvertible"}));
  vi.spyOn(api,"listMeasurements").mockImplementation(async (_f,params)=>params?.metric_type==="hrv"?hrv:[...hr,...rejected]);
  vi.spyOn(api,"listSleep").mockResolvedValue([{id:"s",member_id:"p",night_of:"2026-10-16",duration_min:480,duration_basis:"reported"} as never]); // A reported asleep total
  vi.spyOn(api,"listAssessments").mockResolvedValue([{taken_on:"2026-10-16",score:15} as never]);
  mount(<ReadinessCard familyId="f" memberId="p" />);
  expect(await screen.findByText("82")).toBeTruthy();
  expect(screen.getByText(/10 excluded from calculations/)).toBeTruthy();
});

it("all-excluded readiness data cannot create a score", async () => {
  vi.useFakeTimers({toFake:["Date"]}); vi.setSystemTime(new Date("2026-10-16T12:00:00Z"));
  vi.spyOn(api,"listMeasurements").mockResolvedValue([row(999,{canonical_status:"unconvertible",canonical_value:null})]);
  vi.spyOn(api,"listSleep").mockResolvedValue([]);
  vi.spyOn(api,"listAssessments").mockResolvedValue([]);
  mount(<ReadinessCard familyId="f" memberId="p" />);
  expect(await screen.findByText(/Readiness unavailable/)).toBeTruthy();
  expect(screen.queryByText("Readiness today")).toBeNull();
});

it("an empty cumulative sparkline window cannot print NaN or zero activity", async () => {
  vi.useFakeTimers({toFake:["Date"]});vi.setSystemTime(new Date("2026-10-18T12:00:00Z"));
  localStorage.setItem("mm_sparkline_days","14");
  vi.spyOn(api,"getMeasurementIndex").mockResolvedValue({complete:true,readings:[row(300,{metric_type:"steps",unit:"steps",canonical_unit:"steps",measured_at:"2026-09-16T08:00:00Z"})]});
  vi.spyOn(api,"listMetricRanges").mockResolvedValue([]);
  mount(<MeasurementSparklines familyId="f" memberId="p" />);
  expect(await screen.findByText("Latest total unavailable in this window")).toBeTruthy();
  expect(screen.queryByText(/NaN/)).toBeNull();
  localStorage.removeItem("mm_sparkline_days");
});
