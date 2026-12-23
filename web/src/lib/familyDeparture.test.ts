import { expect, it } from "vitest";
import copy from "../../../tests/fixtures/family_departure_v1.json";
import { RECOVERY_PROMPT_ACTION, RECOVERY_PROMPT_BODY, RECOVERY_PROMPT_TITLE } from "@/components/home/RecoveryPhrasePromptCard";
import { ERASURE_COPY, noOwnerWarning } from "@/lib/erasure";
import { MOVE_OUT_UNCONFIRMED, MOVE_OUT_UNCONFIRMED_TITLE, MOVED_OUT_BODY, MOVED_OUT_TITLE } from "@/providers/LeaveFamilyResultProvider";

// ↔ Android FamilyDepartureCopyTest.kt / iOS FamilyDepartureCopyTests.swift, on the same file.
it("says the same words as the phones", () => {
  expect({
    no_owner_warning: noOwnerWarning("{family}"),
    no_owner_left: ERASURE_COPY.noOwnerLeft,
    moved_out_title: MOVED_OUT_TITLE,
    moved_out_body: MOVED_OUT_BODY,
    move_out_unconfirmed_title: MOVE_OUT_UNCONFIRMED_TITLE,
    move_out_unconfirmed: MOVE_OUT_UNCONFIRMED,
    recovery_prompt_title: RECOVERY_PROMPT_TITLE,
    recovery_prompt_body: RECOVERY_PROMPT_BODY,
    recovery_prompt_action: RECOVERY_PROMPT_ACTION,
  }).toEqual(copy);
});
