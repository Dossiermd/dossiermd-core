import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { WriteGate } from "./WriteGate";

// WriteGate reads role + demo state from context hooks — stub both so each of its three
// states (editor / read-only viewer / demo session) is drivable without providers.
const state = { canEdit: true, isDemo: false };
vi.mock("@/lib/roles", () => ({ useUnitRole: () => ({ canEdit: state.canEdit }) }));
vi.mock("@/providers/AuthProvider", () => ({
  useAuth: () => ({ user: { is_demo: state.isDemo } }),
}));

afterEach(cleanup);

describe("WriteGate", () => {
  it("renders children untouched for an editor (member and above)", () => {
    state.canEdit = true;
    state.isDemo = false;
    const { container } = render(
      <WriteGate>
        <button>Add</button>
      </WriteGate>,
    );
    expect(screen.getByRole("button", { name: "Add" })).toBeTruthy();
    expect(container.querySelector("[aria-disabled]")).toBeNull();
  });

  it("hides children (renders the fallback) for a read-only viewer", () => {
    state.canEdit = false;
    state.isDemo = false;
    render(
      <WriteGate fallback={<span>view only</span>}>
        <button>Add</button>
      </WriteGate>,
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText("view only")).toBeTruthy();
  });

  it("renders children disabled-visible with the sign-up tooltip for a demo session", () => {
    // The demo user is also a viewer — the is_demo check must win over the hide.
    state.canEdit = false;
    state.isDemo = true;
    const { container } = render(
      <WriteGate>
        <button>Add</button>
      </WriteGate>,
    );
    expect(screen.getByRole("button", { name: "Add" })).toBeTruthy(); // visible, not hidden
    const wrap = container.querySelector('[aria-disabled="true"]') as HTMLElement;
    expect(wrap).not.toBeNull();
    expect(wrap.title).toMatch(/read-only demo/i);
    // Interaction is blocked on the child side (pointer-events) so the tooltip hovers.
    expect(wrap.querySelector(".pointer-events-none")?.contains(screen.getByRole("button"))).toBe(
      true,
    );
  });

  it("keeps an own-account control for a read-only viewer, and still gates the demo", () => {
    state.canEdit = false;
    state.isDemo = false;
    const control = (
      <WriteGate anyRole>
        <button>Sign out everywhere</button>
      </WriteGate>
    );
    const { container, rerender } = render(control);
    expect(screen.getByRole("button")).toBeTruthy();
    expect(container.querySelector("[aria-disabled]")).toBeNull();
    state.isDemo = true;
    rerender(<div>{control}</div>);
    expect(container.querySelector('[aria-disabled="true"]')).not.toBeNull();
  });

  it("merges className onto the demo wrapper (layout where the child is a flex item)", () => {
    state.canEdit = false;
    state.isDemo = true;
    const { container } = render(
      <WriteGate className="ml-auto">
        <button>Add</button>
      </WriteGate>,
    );
    const wrap = container.querySelector('[aria-disabled="true"]') as HTMLElement;
    expect(wrap.className).toContain("ml-auto");
    expect(wrap.className).toContain("inline-block"); // base classes preserved
  });
});
