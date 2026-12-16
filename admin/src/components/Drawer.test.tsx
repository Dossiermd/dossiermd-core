import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { Drawer } from "./Drawer";
import { Modal } from "./ui";

afterEach(cleanup);

function Harness({
  onClose = vi.fn(),
  inner = false,
  lone = false,
}: {
  onClose?: () => void;
  inner?: boolean;
  lone?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [modal, setModal] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Open</button>
      <Drawer
        open={open}
        title="Alert detail"
        onClose={() => {
          onClose();
          setOpen(false);
        }}
      >
        <p>Evidence</p>
        <button onClick={() => setModal(true)}>Act</button>
        {inner && modal && (
          <Modal title="Confirm" onClose={() => setModal(false)}>
            {!lone && <button>Yes</button>}
          </Modal>
        )}
      </Drawer>
    </>
  );
}

function ButtonThatRemovesItself() {
  const [done, setDone] = useState(false);
  return done ? <p>Loading</p> : <button onClick={() => setDone(true)}>Acknowledge</button>;
}

it("renders nothing while closed", () => {
  render(<Harness />);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("is a labelled dialog", async () => {
  render(<Harness />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  const dialog = screen.getByRole("dialog", { name: "Alert detail" });
  expect(dialog).toHaveAttribute("aria-modal", "true");
  expect(dialog).toContainElement(document.activeElement as HTMLElement);
});

it("closes on Escape and the close button", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

it("returns focus", async () => {
  render(<Harness />);
  const opener = screen.getByRole("button", { name: "Open" });
  await userEvent.click(opener);
  expect(opener).not.toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(opener).toHaveFocus();
});

it("keeps Tab inside", async () => {
  render(<Harness />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  const close = screen.getByRole("button", { name: "Close" });
  const act = screen.getByRole("button", { name: "Act" });
  expect(close).toHaveFocus();
  await userEvent.tab();
  expect(act).toHaveFocus();
  await userEvent.tab();
  expect(close).toHaveFocus();
  await userEvent.tab({ shift: true });
  expect(act).toHaveFocus();
});

it("closes on a backdrop click but not a click inside", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  const dialog = screen.getByRole("dialog");
  await userEvent.click(dialog);
  expect(onClose).not.toHaveBeenCalled();
  await userEvent.click(dialog.parentElement as HTMLElement);
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("stays open when Escape closes a dialog inside it", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} inner />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.click(screen.getByRole("button", { name: "Act" }));
  expect(screen.getByRole("dialog", { name: "Confirm" })).toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "Confirm" })).not.toBeInTheDocument();
  expect(screen.getByRole("dialog", { name: "Alert detail" })).toBeInTheDocument();
  expect(onClose).not.toHaveBeenCalled();
});

it("wraps Shift+Tab from the panel itself, and still answers Escape after", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.click(screen.getByText("Evidence"));
  expect(screen.getByRole("dialog")).toHaveFocus();
  await userEvent.tab({ shift: true });
  expect(screen.getByRole("button", { name: "Act" })).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("leaves Tab to a dialog opened inside it", async () => {
  render(<Harness inner lone />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.click(screen.getByRole("button", { name: "Act" }));
  const close = within(screen.getByRole("dialog", { name: "Confirm" })).getByRole("button", { name: "Close" });
  expect(close).toHaveFocus();
  await userEvent.tab();
  expect(close).toHaveFocus();
  await userEvent.tab({ shift: true });
  expect(close).toHaveFocus();
});

it("answers Escape after the focused control unmounts", async () => {
  const onClose = vi.fn();
  render(
    <Drawer open title="Alert detail" onClose={onClose}>
      <ButtonThatRemovesItself />
    </Drawer>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  expect(document.body).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("pulls Tab back in after the focused control unmounts", async () => {
  render(
    <>
      <button>Behind</button>
      <Drawer open title="Alert detail" onClose={vi.fn()}>
        <ButtonThatRemovesItself />
      </Drawer>
    </>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
});

it("pulls Shift+Tab back in after the focused control unmounts", async () => {
  render(
    <>
      <Drawer open title="Alert detail" onClose={vi.fn()}>
        <ButtonThatRemovesItself />
      </Drawer>
      <button>Behind</button>
    </>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
  await userEvent.tab({ shift: true });
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
});

it("leaves keys to the step-up prompt above it, even with focus lost", async () => {
  const onDrawerClose = vi.fn();
  // The step-up prompt is a sibling of the page, not a child of the drawer.
  render(
    <>
      <Drawer open title="Alert detail" onClose={onDrawerClose}>
        <button>Act</button>
      </Drawer>
      <Modal title="Confirm it's you" onClose={vi.fn()}>
        <ButtonThatRemovesItself />
      </Modal>
    </>,
  );
  const prompt = within(screen.getByRole("dialog", { name: "Confirm it's you" }));
  await userEvent.click(prompt.getByRole("button", { name: "Acknowledge" }));
  expect(document.body).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(onDrawerClose).not.toHaveBeenCalled();
});

// Under a `space-y-*` parent the overlay took a top margin, so a strip at the
// top of the page stayed live and a click there closed the drawer and any form above it.
it("takes no top margin from a space-y parent, so the whole page is covered", () => {
  render(
    <div className="space-y-4">
      <p>Queue</p>
      <Drawer open title="Alert detail" onClose={vi.fn()}>
        <p>Evidence</p>
      </Drawer>
    </div>,
  );
  const overlay = screen.getByRole("dialog", { name: "Alert detail" }).parentElement as HTMLElement;
  expect(overlay).toHaveClass("fixed", "inset-0");
  // Tailwind's space-y rule sets margin-top on every later child; jsdom loads no Tailwind, so this
  // pins the reset that Chromium was measured against.
  expect(overlay).toHaveClass("!mt-0");
});
