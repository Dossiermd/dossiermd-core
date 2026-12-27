import type { Measurement, MeasurementDaily, SeriesSummary } from "./types";
/** Measurement policy ↔ Python measurement_units.py ↔ Android/iOS Metrics.
 * Snapshot: tests/fixtures/measurement_registry_v1.json; vectors: clinical_correctness.json.
 * Pure: this module is also bundled into the offline viewer.
 */
export interface UnitDefinition {
  canonical_unit: string; dimension: string; allowed_units: string[];
  aliases: Record<string,string>; scale_offset: Record<string,{scale:number;offset:number}>;
  bounds: {hard_min:number;hard_max:number;soft_min:number;soft_max:number;value2_hard_min:number|null;value2_hard_max:number|null}|null;
}
// MEASUREMENT_REGISTRY_V1_JSON_BEGIN
export const MEASUREMENT_REGISTRY_V1_JSON = String.raw`
{
  "registry_version": 1,
  "metrics": {
    "weight": {
      "canonical_unit": "kg",
      "dimension": "mass",
      "allowed_units": [
        "kg",
        "lb",
        "st",
        "g"
      ],
      "aliases": {
        "kg": "kg",
        "kgs": "kg",
        "kilo": "kg",
        "kilos": "kg",
        "kilogram": "kg",
        "kilograms": "kg",
        "kilogramme": "kg",
        "kilogrammes": "kg",
        "lb": "lb",
        "lbs": "lb",
        "pound": "lb",
        "pounds": "lb",
        "st": "st",
        "stone": "st",
        "stones": "st",
        "g": "g",
        "gram": "g",
        "grams": "g"
      },
      "scale_offset": {
        "kg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "lb": {
          "scale": 0.45359237,
          "offset": 0.0
        },
        "st": {
          "scale": 6.35029318,
          "offset": 0.0
        },
        "g": {
          "scale": 0.001,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.2,
        "hard_max": 650.0,
        "soft_min": 2.0,
        "soft_max": 300.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "height": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 280.0,
        "soft_min": 40.0,
        "soft_max": 230.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "waist": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hip": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "head_circumference": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 80.0,
        "soft_min": 30.0,
        "soft_max": 65.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "bmi": {
      "canonical_unit": "kg/m²",
      "dimension": "bmi",
      "allowed_units": [
        "kg/m²"
      ],
      "aliases": {
        "kg/m²": "kg/m²",
        "kg/m2": "kg/m²",
        "kg/m^2": "kg/m²"
      },
      "scale_offset": {
        "kg/m²": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 200.0,
        "soft_min": 12.0,
        "soft_max": 70.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_pressure": {
      "canonical_unit": "mmHg",
      "dimension": "pressure",
      "allowed_units": [
        "mmHg",
        "kPa"
      ],
      "aliases": {
        "mmhg": "mmHg",
        "mm hg": "mmHg",
        "kpa": "kPa"
      },
      "scale_offset": {
        "mmHg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kPa": {
          "scale": 7.50062,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 320.0,
        "soft_min": 80.0,
        "soft_max": 200.0,
        "value2_hard_min": 10.0,
        "value2_hard_max": 220.0
      }
    },
    "heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 300.0,
        "soft_min": 35.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "resting_heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 250.0,
        "soft_min": 35.0,
        "soft_max": 120.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_glucose": {
      "canonical_unit": "mmol/L",
      "dimension": "glucose",
      "allowed_units": [
        "mmol/L",
        "mg/dL"
      ],
      "aliases": {
        "mmol/l": "mmol/L",
        "mmoll": "mmol/L",
        "mmol per l": "mmol/L",
        "mmol/litre": "mmol/L",
        "mg/dl": "mg/dL",
        "mgdl": "mg/dL",
        "mg/dl.": "mg/dL",
        "mg per dl": "mg/dL"
      },
      "scale_offset": {
        "mmol/L": {
          "scale": 1.0,
          "offset": 0.0
        },
        "mg/dL": {
          "scale": 0.0554994394556615,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 60.0,
        "soft_min": 3.0,
        "soft_max": 20.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "temperature": {
      "canonical_unit": "°C",
      "dimension": "temperature",
      "allowed_units": [
        "°C",
        "°F"
      ],
      "aliases": {
        "°c": "°C",
        "c": "°C",
        "celsius": "°C",
        "centigrade": "°C",
        "degc": "°C",
        "deg c": "°C",
        "°celsius": "°C",
        "°f": "°F",
        "f": "°F",
        "fahrenheit": "°F",
        "degf": "°F",
        "deg f": "°F"
      },
      "scale_offset": {
        "°C": {
          "scale": 1.0,
          "offset": 0.0
        },
        "°F": {
          "scale": 0.5555555555555556,
          "offset": -17.77777777777778
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 46.0,
        "soft_min": 35.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "oxygen_saturation": {
      "canonical_unit": "%",
      "dimension": "percentage",
      "allowed_units": [
        "%"
      ],
      "aliases": {
        "%": "%",
        "percent": "%",
        "pct": "%"
      },
      "scale_offset": {
        "%": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 100.0,
        "soft_min": 90.0,
        "soft_max": 100.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "respiratory_rate": {
      "canonical_unit": "/min",
      "dimension": "respiratory_rate",
      "allowed_units": [
        "/min"
      ],
      "aliases": {
        "/min": "/min"
      },
      "scale_offset": {
        "/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 2.0,
        "hard_max": 90.0,
        "soft_min": 8.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "peak_flow": {
      "canonical_unit": "L/min",
      "dimension": "peak_flow",
      "allowed_units": [
        "L/min"
      ],
      "aliases": {
        "l/min": "L/min"
      },
      "scale_offset": {
        "L/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 1200.0,
        "soft_min": 100.0,
        "soft_max": 800.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "inr": {
      "canonical_unit": "",
      "dimension": "ratio",
      "allowed_units": [
        ""
      ],
      "aliases": {
        "": ""
      },
      "scale_offset": {
        "": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 30.0,
        "soft_min": 0.8,
        "soft_max": 8.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "steps": {
      "canonical_unit": "steps",
      "dimension": "steps",
      "allowed_units": [
        "steps"
      ],
      "aliases": {
        "steps": "steps"
      },
      "scale_offset": {
        "steps": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 300000.0,
        "soft_min": 0.0,
        "soft_max": 60000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv": {
      "canonical_unit": "ms",
      "dimension": "rmssd",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv_sdnn": {
      "canonical_unit": "ms",
      "dimension": "sdnn",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "vo2max": {
      "canonical_unit": "mL/kg/min",
      "dimension": "vo2max",
      "allowed_units": [
        "mL/kg/min"
      ],
      "aliases": {
        "ml/kg/min": "mL/kg/min"
      },
      "scale_offset": {
        "mL/kg/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 100.0,
        "soft_min": 15.0,
        "soft_max": 85.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "calories_burned": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 8000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "active_calories": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 6000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "cigarettes": {
      "canonical_unit": "/day",
      "dimension": "cigarettes",
      "allowed_units": [
        "/day"
      ],
      "aliases": {
        "/day": "/day"
      },
      "scale_offset": {
        "/day": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 60.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "alcohol_units": {
      "canonical_unit": "units",
      "dimension": "alcohol_units",
      "allowed_units": [
        "units"
      ],
      "aliases": {
        "units": "units"
      },
      "scale_offset": {
        "units": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 30.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "screen_time": {
      "canonical_unit": "min",
      "dimension": "duration",
      "allowed_units": [
        "min",
        "h"
      ],
      "aliases": {
        "min": "min",
        "mins": "min",
        "minute": "min",
        "minutes": "min",
        "h": "h",
        "hr": "h",
        "hour": "h",
        "hours": "h"
      },
      "scale_offset": {
        "min": {
          "scale": 1.0,
          "offset": 0.0
        },
        "h": {
          "scale": 60,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 1440.0,
        "soft_min": 0.0,
        "soft_max": 960.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    }
  }
}
`;
// MEASUREMENT_REGISTRY_V1_JSON_END
const descriptor = JSON.parse(MEASUREMENT_REGISTRY_V1_JSON) as {
  registry_version: number;
  metrics: Record<string, UnitDefinition>;
};
export const MEASUREMENT_REGISTRY_VERSION = descriptor.registry_version;
export const MEASUREMENT_REGISTRY_V1 = descriptor.metrics;
export const owns = (table: object, key: string) => Object.prototype.hasOwnProperty.call(table, key);

export function metricDefinition(metric: string, registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1): UnitDefinition | undefined {
  return owns(registry, metric) ? registry[metric] : undefined;
}

/**
 * True for a scale whose zero is arbitrary: temperature, and a custom series kept in °C or °F. A CV or a
 * percentage change divides by the value, so the same readings would give another answer in the other unit.
 * TWIN: Android ui/Metrics.kt ↔ iOS UI/Metrics.swift `isIntervalScale`.
 */
export function isIntervalScale(metric: string, unit: string | null | undefined): boolean {
  if (metric === "other") return !!unit?.trim() && normaliseMeasurementUnit("temperature", unit) !== null;
  return metricDefinition(metric)?.dimension === "temperature";
}

export function normaliseMeasurementUnit(metric: string, raw: string | null | undefined, registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1): string | null {
  const d = metricDefinition(metric, registry);
  if (!d) return metric === "other" ? (raw ?? "").trim() : null;
  if (raw == null || !raw.trim()) return d.canonical_unit;
  const key = raw.trim().toLowerCase().replace(/\s+/g, " ").replace(/\s*\/\s*/g, "/");
  return owns(d.aliases, key) ? d.aliases[key] : null;
}

export type ConversionResult =
  | { status: "ok"; value: number }
  | { status: "unsupported"; reason: "unit" | "non_finite" | "count" };

export function convertMetricValueChecked(
  metric: string,
  value: number,
  from: string | null | undefined,
  to: string | null | undefined,
  kind: "value" | "spread" | "total" = "value",
  count?: number,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): ConversionResult {
  const d = metricDefinition(metric, registry);
  const src = normaliseMeasurementUnit(metric, from, registry);
  const dst = normaliseMeasurementUnit(metric, to, registry);
  if (src === null || dst === null || (!d && (metric !== "other" || src !== dst)))
    return { status: "unsupported", reason: "unit" };
  const a = d ? d.scale_offset[src] : { scale: 1, offset: 0 };
  const c = d ? d.scale_offset[dst] : { scale: 1, offset: 0 };
  if (!a || !c || ![a.scale, a.offset, c.scale, c.offset].every(Number.isFinite) || a.scale <= 0 || c.scale <= 0)
    return { status: "unsupported", reason: "unit" };
  if (!Number.isFinite(value)) return { status: "unsupported", reason: "non_finite" };
  if (kind === "total" && (count === undefined || !Number.isInteger(count) || count < 0))
    return { status: "unsupported", reason: "count" };
  const scale = a.scale / c.scale;
  const offset = (a.offset - c.offset) / c.scale;
  const converted = kind === "spread"
    ? Math.abs(scale) * value
    : scale * value + offset * (kind === "total" ? count! : 1);
  return Number.isFinite(converted)
    ? { status: "ok", value: converted }
    : { status: "unsupported", reason: "non_finite" };
}

/** Nullable adapter for existing scalar consumers; unsupported values are withheld. */
export function metricValueOrNull(
  metric: string,
  value: number,
  from: string | null | undefined,
  to: string | null | undefined,
  kind: "value" | "spread" | "total" = "value",
  count?: number,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): number | null {
  const r = convertMetricValueChecked(metric, value, from, to, kind, count, registry);
  return r.status === "ok" ? r.value : null;
}

/** Round visible text/editor seeds only. Never use in calculations. */
export function tidyNumber(v: number): number {
  return Math.round(v * 100) / 100;
}

/** Checked fetched observations only. Twins: Android ui/Metrics.kt ↔ iOS UI/Metrics.swift.
 * Capture drafts, originals in detail tables and edit seeds never cross this projection.
 */
export function measurementForComputation(
  m: Measurement,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): Measurement | null {
  if (m.canonical_version !== MEASUREMENT_REGISTRY_VERSION) return null;
  const d = metricDefinition(m.metric_type, registry);
  if (m.metric_type === "other") {
    if (m.canonical_status !== "custom" || !Number.isFinite(m.value) ||
        (m.value2 != null && !Number.isFinite(m.value2))) return null;
    return { ...m, unit: m.unit ?? "" };
  }
  if (!d || m.canonical_status !== "ready" || m.canonical_unit !== d.canonical_unit ||
      typeof m.canonical_value !== "number" || !Number.isFinite(m.canonical_value) ||
      (m.canonical_value2 != null && !Number.isFinite(m.canonical_value2)) ||
      ((m.metric_type === "blood_pressure" || m.value2 != null) && typeof m.canonical_value2 !== "number")) return null;
  return { ...m, value: m.canonical_value, value2: m.canonical_value2 ?? null, unit: d.canonical_unit };
}

/** Project an ORIGINAL once, then use its returned values directly in numerical helpers. */
export function measurementForDisplay(
  m: Measurement,
  unit: string,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): Measurement | null {
  const c = measurementForComputation(m, registry);
  if (!c) return null;
  const value = metricValueOrNull(c.metric_type, c.value, c.unit, unit, "value", undefined, registry);
  const value2 = c.value2 == null ? null : metricValueOrNull(c.metric_type, c.value2, c.unit, unit, "value", undefined, registry);
  const normalised = normaliseMeasurementUnit(c.metric_type, unit, registry);
  if (value === null || (c.value2 != null && value2 === null) || normalised === null) return null;
  return { ...c, value, value2, unit: normalised };
}

/**
 * A canonical bucket shown in `unit`: extremes and means are affine, spreads scale-only, and
 * the total is `scale * total + offset * count`. A custom or mixed-unit bucket is returned as
 * it is (it has no conversion); null when a present figure cannot be converted.
 * TWIN: Android ui/Metrics.kt ↔ iOS UI/Metrics.swift `measurementDailyForDisplay`.
 */
export function measurementDailyForDisplay(
  d: MeasurementDaily,
  unit: string,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): MeasurementDaily | null {
  if (d.metric_type === "other" || d.mixed_units) return d;
  const to = normaliseMeasurementUnit(d.metric_type, unit, registry);
  if (to === null) return null;
  let failed = false;
  const conv = (v: number | null | undefined, kind: "value" | "spread" | "total" = "value") => {
    if (v == null) return v ?? null;
    const out = metricValueOrNull(d.metric_type, v, d.unit, to, kind, kind === "total" ? d.count : undefined, registry);
    if (out === null) failed = true;
    return out;
  };
  const out: MeasurementDaily = {
    ...d,
    unit: d.count > 0 ? to : d.unit,
    mean: conv(d.mean), min: conv(d.min), max: conv(d.max), first: conv(d.first), last: conv(d.last),
    total: conv(d.total, "total"), sd: conv(d.sd, "spread"), sd_sample: conv(d.sd_sample, "spread"),
    value2_mean: conv(d.value2_mean), value2_min: conv(d.value2_min), value2_max: conv(d.value2_max),
    value2_first: conv(d.value2_first), value2_last: conv(d.value2_last), value2_sd: conv(d.value2_sd, "spread"),
  };
  return failed ? null : out;
}

/**
 * The descriptive statistics of a canonical window summary, shown in `unit` (web's analytics
 * panel renders the server summary; Android/iOS take only its counts, so there is no twin).
 * Unit-bearing policy fields that are not converted here are cleared, never left canonical.
 */
export function seriesSummaryForDisplay(
  s: SeriesSummary,
  unit: string,
  registry: Record<string, UnitDefinition> = MEASUREMENT_REGISTRY_V1,
): SeriesSummary | null {
  const to = normaliseMeasurementUnit(s.metric_type, unit, registry);
  if (s.metric_type === "other" || to === null || to === normaliseMeasurementUnit(s.metric_type, s.unit, registry)) return s;
  let failed = false;
  const conv = <T extends number | null | undefined>(v: T, kind: "value" | "spread" = "value"): T => {
    if (v == null) return v;
    const out = metricValueOrNull(s.metric_type, v, s.unit, to, kind, undefined, registry);
    if (out === null) failed = true;
    return (out ?? v) as T;
  };
  const stats = <P extends { mean?: number | null; min?: number | null; max?: number | null; first?: number | null;
    last?: number | null; median?: number | null; p25?: number | null; p75?: number | null; sd?: number | null;
    sd_population?: number | null; histogram?: { lo: number; hi: number; count: number }[];
    by_hour?: { hour: number; n: number; mean: number }[]; by_weekday?: { weekday: number; n: number; mean: number }[] }>(p: P): P => ({
    ...p,
    mean: conv(p.mean), min: conv(p.min), max: conv(p.max), first: conv(p.first), last: conv(p.last),
    median: conv(p.median), p25: conv(p.p25), p75: conv(p.p75),
    sd: conv(p.sd, "spread"), sd_population: conv(p.sd_population, "spread"),
    histogram: p.histogram?.map(b => ({ ...b, lo: conv(b.lo), hi: conv(b.hi) })),
    by_hour: p.by_hour?.map(h => ({ ...h, mean: conv(h.mean) })),
    by_weekday: p.by_weekday?.map(w => ({ ...w, mean: conv(w.mean) })),
  });
  const out: SeriesSummary = {
    ...stats(s),
    unit: to,
    profile: (s.profile ?? []).map(p => ({ ...p, p5: conv(p.p5), p25: conv(p.p25), p50: conv(p.p50), p75: conv(p.p75), p95: conv(p.p95) })),
    value2: s.value2 ? { ...stats(s.value2), trend: null } : s.value2,
    latest: null, trend: null, daily_totals: null, resolved_range: null,
    bands: [], verdicts: [], consensus_distributions: {},
  };
  return failed ? null : out;
}

export function measurementReviewLabel(status: string | null | undefined): string | null {
  return status === "ready" || status === "custom" ? null : "Unit needs review — excluded from calculations";
}
