import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { BlurredPreview, LoadError } from "./feedback";

afterEach(cleanup);

/**
 * The blurred first-run preview must show the prompt to assistive tech while keeping the
 * decorative sample data out of the accessibility tree (aria-hidden + non-interactive).
 */
describe("BlurredPreview", () => {
  it("renders the prompt and hides the sample preview from screen readers", () => {
    const { getByText, container } = render(
      <BlurredPreview title="No readings yet" description="Log a reading to start." sample="chart" />,
    );
    expect(getByText("No readings yet")).toBeTruthy();
    expect(getByText("Log a reading to start.")).toBeTruthy();

    const decorative = container.querySelector('[aria-hidden="true"]');
    expect(decorative).toBeTruthy();
    expect(decorative?.className).toContain("blur-[6px]");
    expect(decorative?.className).toContain("pointer-events-none");
  });

  it("accepts a custom sample node", () => {
    const { getByTestId } = render(
      <BlurredPreview title="Empty" sample={<div data-testid="custom-sample">x</div>} />,
    );
    expect(getByTestId("custom-sample")).toBeTruthy();
  });
});

/**
 * The canonical failed-read state: a failed read must never look like "nothing
 * here". It is announced (role="alert"), carries only the caller's fixed copy, and offers a
 * retry only when the caller can actually retry.
 */
describe("LoadError", () => {
  it("keeps a designed failure sentence and its reference without adding generic copy", () => {
    const reference = "c2959ed8-d071-45dd-970b-ad3570aeeae6";
    const retry = vi.fn();
    render(<LoadError title="Could not load immunisations"
      description="The record could not be read. Try again to see the doses recorded for this person."
      failure={{ kind: "server", requestId: reference }} onRetry={retry} />);
    expect(screen.getByRole("alert").textContent).toBe("Could not load immunisations The record could not be read. Try again to see the doses recorded for this person.");
    expect(screen.getByText(`Reference: ${reference}`)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("panel: announces the title and description and retries once per click", () => {
    const onRetry = vi.fn();
    render(
      <LoadError
        title="Couldn't load reminders"
        description="We couldn't check what's due just now."
        onRetry={onRetry}
      />,
    );
    const alert = screen.getByRole("alert");
    expect(within(alert).getByText("Couldn't load reminders")).toBeTruthy();
    expect(within(alert).getByText("We couldn't check what's due just now.")).toBeTruthy();

    const button = screen.getByRole("button", { name: /try again/i });
    // Idle: no spinner in the button.
    expect(within(button).queryByRole("status")).toBeNull();
    fireEvent.click(button);
    expect(onRetry).toHaveBeenCalledTimes(1);
    // The frozen contract is `onRetry: () => void` — the click event is not forwarded (a
    // caller passing `q.refetch` must not receive a SyntheticEvent as its options).
    expect(onRetry).toHaveBeenCalledWith();
  });

  it("offers no Try again button when the caller can't retry", () => {
    render(<LoadError title="Couldn't load reminders" />);
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  // The spinner is decorative: a role="status" inside the button made its accessible name
  // "LoadingTry again" and nested a live region inside the alert. aria-busy carries "in progress".
  it("disables Try again and shows a spinner while a retry is in flight, keeping its name", () => {
    const onRetry = vi.fn();
    render(<LoadError title="Couldn't load reminders" onRetry={onRetry} retrying />);
    const button = screen.getByRole("button", { name: "Try again" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.querySelector("svg.animate-spin")?.getAttribute("aria-hidden")).toBe("true");
    expect(within(button).queryByRole("status")).toBeNull();
    fireEvent.click(button);
    expect(onRetry).not.toHaveBeenCalled();
  });

  it("retrying never submits a surrounding form", () => {
    const onRetry = vi.fn();
    const onSubmit = vi.fn();
    render(
      <form
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
      >
        <LoadError variant="inline" title="Couldn't load linked families" onRetry={onRetry} />
      </form>,
    );
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("inline: title and description share one alert line and the retry doesn't print", () => {
    render(
      <LoadError
        variant="inline"
        title="Couldn't load linked families"
        description="Showing only this family's tree for now."
        onRetry={() => {}}
      />,
    );
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0].textContent).toMatch(
      /Couldn['’]t load linked families Showing only this family['’]s tree for now\./,
    );
    const button = screen.getByRole("button", { name: /try again/i });
    expect(button.className).toContain("print:hidden");
  });

  // Twins: Android ScopedReadStateTest ↔ iOS PollReadErrorTests.
  it("updates visible failure copy while unchanged background polls leave the live message alone", () => {
    const props = { includeReason: true, title: "Couldn't refresh your readings.", description: "Showing saved information.", onRetry: vi.fn() };
    const view = render(<LoadError {...props} failure={{ kind: "server" }} />);
    const alert = screen.getByRole("alert");
    const message = alert.firstChild;
    expect(alert.textContent).toContain("DossierMD couldn't load this information. Try again.");
    const observer = new MutationObserver(() => {});
    observer.observe(alert, { subtree: true, childList: true, characterData: true });
    for (const retrying of [true, false, true, false]) {
      view.rerender(<LoadError {...props} retrying={retrying}
        failure={{ kind: "server", requestId: retrying ? "c2959ed8-d071-45dd-970b-ad3570aeeae6" : "d2959ed8-d071-45dd-970b-ad3570aeeae6" }} />);
      expect(screen.getByRole("alert")).toBe(alert);
      expect(alert.firstChild).toBe(message);
      expect(observer.takeRecords()).toHaveLength(0);
    }
    view.rerender(<LoadError includeReason title="Couldn't load your readings." description="Access changed."
      onRetry={props.onRetry} failure={{ kind: "denied" }} />);
    expect(alert.textContent).toBe("Couldn't load your readings. Access changed. You don't have access to this information.");
    expect(alert.textContent).not.toContain("Showing saved information.");
    view.rerender(<LoadError includeReason title="Couldn't load your readings." onRetry={props.onRetry}
      failure={{ kind: "removed" }} />);
    expect(alert.textContent).toBe("Couldn't load your readings. This information is no longer available.");
    observer.disconnect();
  });

  it("does not force a second announcement when an explicit retry already changes the failure copy", () => {
    const props = { includeReason: true, title: "Couldn't load your readings.", onRetry: vi.fn() };
    const view = render(<LoadError {...props} failure={{ kind: "server" }} />);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    view.rerender(<LoadError {...props} retrying failure={{ kind: "server" }} />);
    const alert = screen.getByRole("alert");
    const message = alert.firstChild;
    view.rerender(<LoadError {...props} failure={{ kind: "denied" }} />);
    expect(alert.textContent).toContain("You don't have access to this information.");
    // Updating the live text announces the changed reason; re-inserting it would repeat it.
    expect(alert.firstChild).toBe(message);
  });
});
