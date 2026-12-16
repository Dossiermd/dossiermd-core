import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CountryField } from "./CountryField";

afterEach(cleanup);

describe("CountryField", () => {
  it.each([
    ["UK", "United Kingdom", "GB"], ["USA", "United States", "US"],
    ["England", "United Kingdom", "GB"], ["Holland", "Netherlands", "NL"],
    ["Turkey", "Türkiye", "TR"], ["Cote", "Côte d'Ivoire", "CI"],
    ["Aland", "Åland Islands", "AX"],
  ])("finds %s through the canonical country picker", async (query, label, code) => {
    const onChange = vi.fn();
    render(<CountryField value="GB" onChange={onChange} />);
    await userEvent.click(screen.getByLabelText("Country"));
    await userEvent.keyboard(query);
    expect(screen.getAllByRole("option")[0].textContent).toContain(label);
    await userEvent.keyboard("{Enter}");
    // Picking the already committed country just closes the popup.
    if (code === "GB") expect(onChange).not.toHaveBeenCalled();
    else expect(onChange).toHaveBeenCalledWith(code);
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("browses all 249 countries in accent-folded order", async () => {
    render(<CountryField value="GB" onChange={vi.fn()} />);
    await userEvent.click(screen.getByLabelText("Country"));
    const options = screen.getAllByRole("option");
    expect(options).toHaveLength(249);
    expect(options[1].textContent).toContain("Åland Islands");
    expect(screen.getByRole("option", { selected: true }).textContent).toContain("United Kingdom");
  });

  it("commits the ISO code, not the typed text", async () => {
    const onChange = vi.fn();
    render(<CountryField value="" onChange={onChange} />);

    await userEvent.type(screen.getByLabelText("Country"), "Germ");
    await userEvent.click(await screen.findByText("Germany"));

    expect(onChange).toHaveBeenCalledWith("DE");
  });

  it("refuses free text — an unmatched query commits nothing", async () => {
    const onChange = vi.fn();
    render(<CountryField value="" onChange={onChange} />);

    const input = screen.getByLabelText("Country");
    await userEvent.type(input, "Freedonia");
    await userEvent.tab();

    // The server validates independently, but the picker must never hand it a value it
    // would 422 — the user would have no way to see why signup failed.
    expect(onChange).not.toHaveBeenCalled();
  });

  it("shows the selected country by name", () => {
    render(<CountryField value="GB" onChange={vi.fn()} />);
    expect((screen.getByLabelText("Country") as HTMLInputElement).value).toBe("United Kingdom");
  });

  it("offers a clear option only when unsetting is allowed", async () => {
    const { unmount } = render(<CountryField value="" onChange={vi.fn()} allowUnset />);
    await userEvent.click(screen.getByLabelText("Country"));
    expect(await screen.findByText("— Not set —")).toBeTruthy();
    unmount();

    // Account creation requires a real answer, so the escape hatch is absent there.
    render(<CountryField value="" onChange={vi.fn()} />);
    await userEvent.click(screen.getByLabelText("Country"));
    expect(screen.queryByText("— Not set —")).toBeNull();
  });

  it("renders an availability refusal as the field's error", () => {
    render(
      <CountryField value="RU" onChange={vi.fn()} error="DossierMD isn't available there yet." />,
    );
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toBe("DossierMD isn't available there yet.");
  });
});
