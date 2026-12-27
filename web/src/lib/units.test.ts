import { expect, it } from "vitest";
import { convertMetricValueChecked, isIntervalScale, tidyNumber } from "./units";

// MEASUREMENT_UNIT_VECTORS_V1_BEGIN
const MEASUREMENT_UNIT_VECTORS_V1 = `
[
  ["U01","blood_glucose",90.091,"mg/dL","mmol/L","value",null,5],
  ["U02","blood_glucose",180.182,"MG/DL","mmol/L","value",null,10],
  ["U03","blood_glucose",5,"mmol/L","mg/dL","value",null,90.091],
  ["U04","blood_glucose",5.40546,"mg/dL","mmol/L","value",null,0.3],
  ["U05","blood_glucose",1081.092,"mg/dL","mmol/L","value",null,60],
  ["U06","blood_glucose",6.2,"","mmol/L","value",null,6.2],
  ["U07","blood_glucose",6.2,null,"mmol/L","value",null,6.2],
  ["U08","blood_glucose",90.091," mg / dl ","mmol/L","value",null,5],
  ["U09","weight",1000,"g","kg","value",null,1],
  ["U10","weight",10,"lbs","kg","value",null,4.5359237],
  ["U11","weight",2,"Kilogrammes","kg","value",null,2],
  ["U12","height",1750,"mm","cm","value",null,175],
  ["U13","blood_pressure",16,"kPa","mmHg","value",null,120.00992],
  ["U14","screen_time",2,"hours","min","value",null,120],
  ["U15","active_calories",418.4,"kJ","kcal","value",null,100],
  ["U16","temperature",98.6,"deg F","°C","value",null,37],
  ["U17","temperature",25,"°C","°F","value",null,77],
  ["U18","temperature",5,"°C","°F","spread",null,9],
  ["U19","temperature",50,"°C","°F","total",2,154],
  ["U20","temperature",154,"°F","°C","total",2,50],
  ["U21","temperature",0,"°C","°F","total",0,0],
  ["U22","temperature",50,"°C","°F","total",null,null],
  ["U23","inr",1.2,"  ","","value",null,1.2],
  ["U24","cigarettes",4,"/day","/day","value",null,4],
  ["U25","alcohol_units",2,"drinks","units","value",null,null],
  ["U26","heart_rate",60,"/min","bpm","value",null,null],
  ["U27","respiratory_rate",12,"bpm","/min","value",null,null],
  ["U28","weight",5,"constructor","kg","value",null,null],
  ["U29","weight",5,"kg","cm","value",null,null],
  ["U30","weight",0,"zzz","kg","value",null,null],
  ["U31","other",-2,"cups","cups","value",null,-2],
  ["U32","other",2,"kg","lb","value",null,null]
]
`;
// MEASUREMENT_UNIT_VECTORS_V1_END
it("matches every shared literal vector", () => {
  for (const [id,metric,value,from,to,kind,count,expected] of JSON.parse(MEASUREMENT_UNIT_VECTORS_V1)) {
    const r=convertMetricValueChecked(metric,value,from,to,kind,count ?? undefined);
    expect(r.status,id).toBe(expected===null ? "unsupported" : "ok");
    if(r.status==="ok") expect(Math.abs(r.value-expected),id).toBeLessThanOrEqual(1e-12*Math.max(1,Math.abs(expected)));
  }
});
it("rejects prototype properties, nonfinite values, overflow and invalid total counts",()=>{
  for(const unit of ["__proto__","constructor","toString","zzz"]) expect(convertMetricValueChecked("weight",0,unit,unit).status).toBe("unsupported");
  for(const count of [undefined,-1,1.2,Infinity]) expect(convertMetricValueChecked("temperature",50,"°C","°F","total",count).status).toBe("unsupported");
  expect(convertMetricValueChecked("height",Number.MAX_VALUE,"m","cm").status).toBe("unsupported");
  expect(convertMetricValueChecked("weight",NaN,"kg","kg").status).toBe("unsupported");
});
it("tidies display only",()=>expect(tidyNumber(2.20462)).toBe(2.2));

// TWIN: Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
it.each([
  ["temperature", "°C", true], ["temperature", "°F", true], ["temperature", null, true],
  ["other", "°F", true], ["other", "celsius", true], ["other", "", false], ["other", null, false], ["other", "ml", false],
  ["weight", "kg", false], ["blood_glucose", "mg/dL", false], ["heart_rate", "bpm", false],
] as const)("knows an arbitrary zero: %s in %s", (metric, unit, expected) => {
  expect(isIntervalScale(metric, unit)).toBe(expected);
});
