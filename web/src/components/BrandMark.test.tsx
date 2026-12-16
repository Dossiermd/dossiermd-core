import type { ReactElement } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";
import { MARK_BODY, MARK_BODY_SMALL, MARK_BOUNDS } from "@dossiermd/shared/brand/markPaths";

afterEach(cleanup);

const svgOf = (container: HTMLElement) => container.querySelector("svg") as SVGSVGElement;

describe("BrandMark", () => {
  it("is hidden from assistive tech without a title, so a wordmark beside it is read once", () => {
    const { container } = render(<BrandMark />);
    expect(svgOf(container).getAttribute("aria-hidden")).toBe("true");
    expect(svgOf(container).getAttribute("role")).toBeNull();
  });

  it("is a named image with a title", () => {
    render(<BrandMark title="DossierMD" />);
    expect(screen.getByRole("img", { name: "DossierMD" })).toBeTruthy();
  });

  it("auto follows the theme's mark variables and never the accent colour", () => {
    const { container } = render(<BrandMark />);
    const paths = [...container.querySelectorAll("path")];
    // var() goes in a style declaration, never a presentation attribute: an engine that rejects
    // var() in `fill="…"` would paint the mark black.
    expect(paths.map((path) => path.getAttribute("fill"))).toEqual([null, null]);
    const styles = paths.map((path) => path.getAttribute("style") ?? "");
    expect(styles[0]).toContain("var(--dm-mark-body, #117067)");
    expect(styles[1]).toContain("var(--dm-mark-highlight, #A6D9CB)");
    expect(styles.join(" ")).not.toContain("--primary");
  });

  it("fills the body even-odd so the counter stays open", () => {
    const { container } = render(<BrandMark variant="primary" />);
    expect(container.querySelector("path")?.getAttribute("fill-rule")).toBe("evenodd");
  });

  it("uses fixed brand colours for the explicit variants", () => {
    const fillsOf = (variant: "primary" | "reversed" | "ink") => {
      const { container } = render(<BrandMark variant={variant} />);
      const fills = [...container.querySelectorAll("path")].map((path) => path.getAttribute("fill"));
      cleanup();
      return fills;
    };
    expect(fillsOf("primary")).toEqual(["#117067", "#A6D9CB"]);
    expect(fillsOf("reversed")).toEqual(["#FDFBF7", "#A6D9CB"]);
    expect(fillsOf("ink")).toEqual(["currentColor", "currentColor"]);
  });

  it("crops a bare mark to its bounds so size is the mark's height", () => {
    const { container } = render(<BrandMark size={40} />);
    const svg = svgOf(container);
    const { x, y, width, height } = MARK_BOUNDS;
    expect(svg.getAttribute("viewBox")).toBe(`${x} ${y} ${width} ${height}`);
    expect(svg.getAttribute("height")).toBe("40");
    expect(svg.getAttribute("width")).toBe(String(Math.round((40 * width) / height * 100) / 100));
  });

  it("draws a boxed mark as a size square: box, D, fold", () => {
    const { container } = render(<BrandMark boxed variant="primary" size={60} />);
    const svg = svgOf(container);
    expect(svg.getAttribute("viewBox")).toBe("0 0 100 100");
    expect([svg.getAttribute("width"), svg.getAttribute("height")]).toEqual(["60", "60"]);
    const paths = [...container.querySelectorAll("path")];
    expect(paths.map((path) => path.getAttribute("fill"))).toEqual(["#117067", "#FDFBF7", "#A6D9CB"]);
    // A 60 px box draws its D 31.8 px tall: the full mark.
    expect(paths[1].getAttribute("d")).toBe(MARK_BODY);
    expect(paths[1].getAttribute("fill-rule")).toBe("evenodd");
  });

  it("reverses the box on a dark surface: cream, as the old letter box was", () => {
    const { container } = render(<BrandMark boxed variant="reversed" />);
    expect([...container.querySelectorAll("path")].map((path) => path.getAttribute("fill"))).toEqual(["#F3EFE7", "#117067", "#A6D9CB"]);
  });

  it("boxed auto follows the theme's box variables and never the accent colour", () => {
    const { container } = render(<BrandMark boxed />);
    const styles = [...container.querySelectorAll("path")].map((path) => path.getAttribute("style") ?? "");
    expect(styles[0]).toContain("var(--dm-mark-box, #117067)");
    expect(styles[1]).toContain("var(--dm-mark-box-body, #FDFBF7)");
    expect(styles[2]).toContain("var(--dm-mark-box-highlight, #A6D9CB)");
    expect(styles.join(" ")).not.toContain("--primary");
  });

  it("cuts the D out of a one-colour box for ink", () => {
    const { container } = render(<BrandMark boxed variant="ink" size={60} />);
    const paths = [...container.querySelectorAll("path")];
    expect(paths).toHaveLength(1);
    expect(paths[0].getAttribute("fill")).toBe("currentColor");
    expect(paths[0].getAttribute("fill-rule")).toBe("evenodd");
    expect(paths[0].getAttribute("d")?.endsWith(MARK_BODY)).toBe(true);
  });

  it("switches to the small mark when the D is drawn under 24 px", () => {
    const bodyOf = (element: ReactElement) => {
      const { container } = render(element);
      const paths = [...container.querySelectorAll("path")];
      const d = paths[paths.length - 2].getAttribute("d");
      cleanup();
      return d;
    };
    // The site header's 34 px box: an 18 px D.
    expect(bodyOf(<BrandMark boxed variant="primary" size={34} />)).toBe(MARK_BODY_SMALL);
    expect(bodyOf(<BrandMark boxed variant="primary" size={46} />)).toBe(MARK_BODY);
    expect(bodyOf(<BrandMark variant="primary" size={20} />)).toBe(MARK_BODY_SMALL);
    expect(bodyOf(<BrandMark variant="primary" size={24} />)).toBe(MARK_BODY);
  });
});
