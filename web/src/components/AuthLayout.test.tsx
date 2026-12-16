import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { AuthLayout } from "./AuthLayout";

afterEach(cleanup);

describe("AuthLayout brand hero", () => {
  it("shows the boxed D above the wordmark heading, hidden so the name is read once", () => {
    render(
      <AuthLayout title="Sign in" subtitle="Welcome back" brand>
        <p>form</p>
      </AuthLayout>,
    );
    const heading = screen.getByRole("heading", { level: 1, name: "DossierMD" });
    const mark = heading.previousElementSibling;
    expect(mark?.tagName.toLowerCase()).toBe("svg");
    expect([mark?.getAttribute("viewBox"), mark?.getAttribute("width")]).toEqual(["0 0 100 100", "60"]);
    expect(mark?.getAttribute("aria-hidden")).toBe("true");
    expect(screen.queryByText("D", { exact: true })).toBeNull();
  });
});
