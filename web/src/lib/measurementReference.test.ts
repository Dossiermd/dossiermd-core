import { afterEach, expect, it, vi } from "vitest";
import { api } from "./api";

afterEach(() => vi.unstubAllGlobals());
it("fetches reference data without losing an empty INR unit or future version", async () => {
  const body = { registry_version: 999, metrics: { inr: { canonical_unit: "", dimension: "ratio", allowed_units: [""], aliases: { "": "" }, scale_offset: { "": {scale:1,offset:0} }, bounds: null } }, urgent_resources: {version:1,country:null,emergency_action:"call your local emergency number",fallback_emergency_action:"call your local emergency number"} };
  const fetcher=vi.fn().mockResolvedValue(new Response(JSON.stringify(body),{status:200}));
  vi.stubGlobal("fetch", fetcher);
  expect(await api.getMeasurementReference()).toEqual(body);
  expect(String(fetcher.mock.calls[0][0])).toContain("/measurement-reference");
});

import { selectMeasurementRegistry } from "./measurementReference";
import { MEASUREMENT_REGISTRY_V1 } from "./units";
it("accepts only the exact bundled version and descriptor",()=>{
  expect(selectMeasurementRegistry(undefined).source).toBe("bundled");
  const valid={registry_version:1,metrics:MEASUREMENT_REGISTRY_V1};
  expect(selectMeasurementRegistry(valid).source).toBe("server");
  expect(selectMeasurementRegistry({...valid,registry_version:999}).unsupportedVersion).toBe(true);
  const changed=JSON.parse(JSON.stringify(valid));
  changed.metrics.weight.scale_offset.kg.scale=2;
  expect(selectMeasurementRegistry(changed).source).toBe("bundled");
});
it("decodes counted rejection receipts and defaults older server responses",async()=>{
  vi.stubGlobal("fetch",vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({measurements:[],skipped_invalid:1,rejected:[{index:2,detail:{code:"measurement_value_out_of_bounds",metric_type:"blood_pressure",field:"value2",entered_unit:"kPa",allowed_units:["mmHg","kPa"],min:1.3,max:29.3}}]}),{status:201})).mockResolvedValueOnce(new Response("[]",{status:201})));
  const body={source:"device" as const,keep_stored:false,measurements:[{}]};
  const counted=await api.batchMeasurements("f",body);
  expect(counted.skipped_cloud).toBe(0);
  expect(counted.rejected[0].detail).toMatchObject({field:"value2",entered_unit:"kPa",max:29.3});
  expect(await api.batchMeasurements("f",body)).toEqual({measurements:[],skipped_cloud:0,skipped_invalid:0,skipped_stored:0,rejected:[]});
});
