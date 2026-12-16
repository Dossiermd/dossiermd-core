import { describe, expect, it } from "vitest";
import type { Member } from "@/lib/types";
import { today } from "@/lib/utils";
import { ageOf } from "./EmergencyCardPage";

function member(over: Partial<Member> = {}): Member {
  return {
    id: "m1",
    display_name: "Iris Vale",
    relationship_label: null,
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: false,
    user_id: null,
    has_photo: false,
    linked_unit_name: null,
    ...over,
  };
}

describe("emergency card age", () => {
  it("shows a deceased person's lifespan, never a present-day age", () => {
    const iris = member({ birth_year: 1938, is_deceased: true, deceased_on: "2020-05-01" });
    expect(ageOf(iris)).toBe("1938–2020");
  });

  it("shows a living person's age from an exact birth date", () => {
    const born = `${Number(today().slice(0, 4)) - 30}-01-01`;
    expect(ageOf(member({ birth_date: born }))).toBe("30y");
  });

  it("marks a year-only age as approximate", () => {
    const years = Number(today().slice(0, 4)) - 1949;
    expect(ageOf(member({ birth_year: 1949 }))).toBe(`about ${years}y`);
  });

  it("is empty when the age is unknown", () => {
    expect(ageOf(member())).toBe("");
    expect(ageOf(undefined)).toBe("");
  });
});
