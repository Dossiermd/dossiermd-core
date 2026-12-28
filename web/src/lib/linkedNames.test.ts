import { expect, it } from "vitest";
import { offerNote, ownRelativeName, relativeName, unreadableOfferNote } from "@/lib/linkedNames";

// ↔ LinkedNamesTest.kt / LinkedNamesTests.swift.
it("never leaves another family's person blank", () => {
  expect(relativeName("Rose Smith", "Smith family")).toBe("Rose Smith");
  expect(relativeName(null, "Smith family")).toBe("Relative from Smith family");
  expect(relativeName("", "Smith family")).toBe("Relative from Smith family");
  expect(relativeName(null)).toBe("Relative from another family");
  expect(ownRelativeName("Grandma")).toBe("Grandma");
  expect(ownRelativeName(null)).toBe("Your relative");
});

it("says what an offer shows and why one can't be confirmed", () => {
  expect(offerNote("Smith family")).toBe(
    "Smith family will see this person's name and birth year, and choose who it is in their family.",
  );
  expect(unreadableOfferNote("Smith family")).toBe(
    "We can't show who this is, so you can't confirm it. Dismiss it and ask Smith family to send it again.",
  );
});
