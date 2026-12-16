/**
 * The analytes labs.ts has a conversion table for, each with an example in both units. The keys
 * and units are the web's own (logic.test.ts checks each pair converts); the example values are
 * the lab's, chosen to look like ordinary results. `vitamin_d` has no table on purpose.
 */
export const ANALYTES: { key: string; label: string; canonical: [string, string]; other: [string, string] }[] = [
  { key: "hba1c", label: "HbA1c", canonical: ["6.2", "%"], other: ["42", "mmol/mol"] },
  { key: "total_cholesterol", label: "Total cholesterol", canonical: ["5.2", "mmol/L"], other: ["201", "mg/dL"] },
  { key: "ldl", label: "LDL cholesterol", canonical: ["3.0", "mmol/L"], other: ["116", "mg/dL"] },
  { key: "hdl", label: "HDL cholesterol", canonical: ["1.4", "mmol/L"], other: ["54", "mg/dL"] },
  { key: "triglycerides", label: "Triglycerides", canonical: ["1.7", "mmol/L"], other: ["150", "mg/dL"] },
  { key: "glucose_fasting", label: "Fasting glucose", canonical: ["5.4", "mmol/L"], other: ["97", "mg/dL"] },
  { key: "glucose_random", label: "Random glucose", canonical: ["6.8", "mmol/L"], other: ["122", "mg/dL"] },
  { key: "creatinine", label: "Creatinine", canonical: ["80", "µmol/L"], other: ["0.9", "mg/dL"] },
  { key: "bilirubin", label: "Bilirubin", canonical: ["12", "µmol/L"], other: ["0.7", "mg/dL"] },
  { key: "calcium", label: "Calcium", canonical: ["2.4", "mmol/L"], other: ["9.6", "mg/dL"] },
  { key: "hemoglobin", label: "Haemoglobin", canonical: ["140", "g/L"], other: ["13.5", "g/dL"] },
  { key: "vitamin_d", label: "Vitamin D (no conversion table)", canonical: ["75", "nmol/L"], other: ["30", "ng/mL"] },
];
