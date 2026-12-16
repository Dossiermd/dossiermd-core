import { act, cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { bootWith, deliverFixtureArchive, resetArchive } from "~/test/archive";
import { FIXTURES, MAYA, THEO } from "~/test/fixtures";
import { ingest } from "./loader";
import { MemberScopeProvider, useMemberScope } from "./scope";

const wrapper = ({ children }: { children: ReactNode }) => (
  <MemberScopeProvider>{children}</MemberScopeProvider>
);

const scope = () => renderHook(() => useMemberScope(), { wrapper });

beforeEach(() => {
  resetArchive();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  resetArchive();
});

describe("the member scope", () => {
  it("starts on the person who exported the archive", () => {
    deliverFixtureArchive();
    const { result } = scope();
    expect(result.current.memberId).toBe(MAYA);
    expect(result.current.member?.is_self).toBe(true);
    expect(result.current.members).toHaveLength(2);
  });

  it("falls back to the first person when nobody is marked as self", () => {
    // An imported archive (or a move-out transport) can carry no `is_self` person.
    ingest(["boot", 0, bootWith([{ key: "members", rows: 2, files: ["members-000.js"] }])]);
    ingest(["members", 0, { rows: FIXTURES.members.map((m) => ({ ...m, is_self: false })) }]);
    const { result } = scope();
    expect(result.current.memberId).toBe(FIXTURES.members[0].id);
  });

  it("switches person on demand", () => {
    deliverFixtureArchive();
    const { result } = scope();
    act(() => result.current.setMemberId(THEO));
    expect(result.current.memberId).toBe(THEO);
    expect(result.current.member?.display_name).toBe("Theo Rivera");
  });

  it("remembers the choice, including the explicit everyone", () => {
    deliverFixtureArchive();
    const first = scope();
    act(() => first.result.current.setMemberId(null));
    expect(first.result.current.memberId).toBeNull();
    cleanup();

    const second = scope();
    expect(second.result.current.memberId).toBeNull();
    expect(second.result.current.member).toBeNull();
  });

  it("ignores a remembered person this archive doesn't contain", () => {
    localStorage.setItem("dmd.viewer.member", "someone-else");
    deliverFixtureArchive();
    const { result } = scope();
    expect(result.current.memberId).toBe(MAYA);
  });

  it("refuses to be used outside the provider", () => {
    expect(() => renderHook(() => useMemberScope())).toThrow(/MemberScopeProvider/);
  });
});
