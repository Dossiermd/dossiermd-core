import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { AuthContext } from "@/providers/AuthProvider";
import { demoMe } from "../../../.storybook/withApp";
import { RECOVERY_PROMPT_ACTION, RECOVERY_PROMPT_TITLE, RecoveryPhrasePromptCard } from "./RecoveryPhrasePromptCard";

vi.mock("@/providers/UnitProvider", () => ({ useUnit: () => ({ activeUnit: { id: "f1", name: "Doe" } }) }));
afterEach(cleanup);

function mount(needed?: string[]) {
  render(<AuthContext.Provider value={{ user: { ...demoMe, recovery_phrase_needed: needed }, loading: false, sessionUnverified: false, login: async () => null, completeTwofa: async () => {}, loginWithPasskey: async () => {}, logout: () => {}, refreshUser: async () => {} }}>
    <MemoryRouter><RecoveryPhrasePromptCard /></MemoryRouter>
  </AuthContext.Provider>);
}

it("asks an owner to make a phrase on the Security page", () => {
  mount(["f1"]);
  expect(screen.getByRole("region", { name: RECOVERY_PROMPT_TITLE })).toBeTruthy();
  expect(screen.getByRole("link", { name: RECOVERY_PROMPT_ACTION }).getAttribute("href")).toBe("/security");
});

it.each([["nothing needed", []], ["another family", ["f2"]], ["an older profile", undefined]])("stays hidden for %s", (_name, needed) => {
  mount(needed);
  expect(screen.queryByText(RECOVERY_PROMPT_TITLE)).toBeNull();
});
