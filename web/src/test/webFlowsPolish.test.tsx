import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemberChip } from "@/components/MemberChip";
import type { Member } from "@/lib/types";

afterEach(cleanup);

function makeMember(overrides: Partial<Member>): Member {
  return {
    id: "m1",
    display_name: "Alex Morgan",
    relationship_label: null,
    sex: null,
    birth_year: null,
    birth_date: null,
    is_deceased: false,
    deceased_on: null,
    deceased_on_approximate: false,
    blood_type: null,
    is_self: true,
    user_id: "u1",
    has_photo: false,
    linked_unit_name: null,
    ...overrides,
  };
}

function wrap(ui: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      {ui}
    </QueryClientProvider>,
  );
}

describe("Track 2 web flows and polish regressions", () => {
  it("renders a group icon instead of synthetic EI initials for Everyone in the family in MemberChip", () => {
    const everyone = makeMember({ id: "", display_name: "Everyone in the family", is_self: false, user_id: null });
    const alex = makeMember({ id: "m1", display_name: "Alex Morgan" });
    wrap(
      <MemberChip
        familyId="f1"
        members={[everyone, alex]}
        value=""
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText("Everyone")).toBeTruthy();
    expect(screen.queryByText("EI")).toBeNull();
  });

  it("keeps initials avatar for real people without photos in MemberChip", () => {
    const alex = makeMember({ id: "m1", display_name: "Alex Morgan" });
    wrap(
      <MemberChip
        familyId="f1"
        members={[alex]}
        value="m1"
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText("AM")).toBeTruthy();
  });
});
