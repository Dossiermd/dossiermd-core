// The console's one Modal: aria-modal is a promise. Focus moves into
// the dialog, Tab stays inside it, Escape closes it and focus returns to its opener.
import "@testing-library/jest-dom/vitest";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { act, useState } from "react";
import { createRoot } from "react-dom/client";
import { Button, Modal } from "./ui";

afterEach(cleanup);

function Harness({ onClose = vi.fn() }: { onClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Open</button>
      {open && (
        <Modal
          title="Edit operator"
          onClose={() => {
            onClose();
            setOpen(false);
          }}
        >
          <input aria-label="Name" />
          <button>Save</button>
        </Modal>
      )}
    </>
  );
}

it("moves focus into the dialog on open", async () => {
  render(<Harness />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  const dialog = screen.getByRole("dialog", { name: "Edit operator" });
  expect(dialog).toContainElement(document.activeElement as HTMLElement);
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
});

it("traps Tab and Shift+Tab inside the dialog", async () => {
  render(<Harness />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  await userEvent.tab();
  expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Save" })).toHaveFocus();
  await userEvent.tab(); // wraps to the first control, never the page behind
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  await userEvent.tab({ shift: true }); // and back to the last
  expect(screen.getByRole("button", { name: "Save" })).toHaveFocus();
});

it("closes on Escape and restores focus to the opener", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} />);
  const opener = screen.getByRole("button", { name: "Open" });
  await userEvent.click(opener);
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(opener).toHaveFocus();
});

// The console's one Button primitive keeps the 44 px target floor, also
// when a caller narrows its padding (the icon-only theme toggle passes `px-2`). The built
// geometry is measured by web/e2e/tests/shared-consumers.spec.ts.
it("keeps a 44 px minimum target for text and icon-only buttons", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(<>
    <Button>Sign in</Button>
    <Button variant="ghost" className="px-2" aria-label="Toggle theme">◐</Button>
  </>));
  for (const button of host.querySelectorAll("button")) {
    expect(button.className.split(/\s+/)).toEqual(expect.arrayContaining(["min-h-11", "min-w-11"]));
  }
  await act(async () => root.unmount());
  host.remove();
});

// A `space-y-*` parent gives its children a top margin, and a `fixed inset-0`
// overlay takes it too, leaving the top of the page live behind an open dialog.
it("takes no top margin from a space-y parent, so the whole page is covered", async () => {
  render(
    <div className="space-y-8">
      <p>Page</p>
      <Modal title="Mute rule" onClose={vi.fn()}>
        <button>Save</button>
      </Modal>
    </div>,
  );
  const overlay = screen.getByRole("dialog", { name: "Mute rule" }).parentElement as HTMLElement;
  expect(overlay).toHaveClass("fixed", "inset-0");
  // Tailwind's space-y rule sets margin-top on every later child; jsdom loads no Tailwind, so this
  // pins the reset that Chromium was measured against.
  expect(overlay).toHaveClass("!mt-0");
});

// Chromium moves focus to body when the focused button becomes disabled, so a
// busy submit leaves the dialog without its keys. jsdom keeps focus on a disabled button, so these
// tests take the busy button away and blur, to get the browser's state.
function BusyForm({ onClose, work }: { onClose: () => void; work: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal title="Close alert" onClose={busy ? () => undefined : onClose}>
      <input aria-label="Ticket" />
      {busy ? (
        <p>Saving</p>
      ) : (
        <button
          onClick={async () => {
            setBusy(true);
            try {
              await work();
            } finally {
              setBusy(false);
            }
          }}
        >
          Submit
        </button>
      )}
    </Modal>
  );
}

it("answers Escape from the document once focus has left it", async () => {
  const onClose = vi.fn();
  render(<Harness onClose={onClose} />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  (document.activeElement as HTMLElement).blur();
  expect(document.body).toHaveFocus();
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("pulls Tab and Shift+Tab back in once focus has left it", async () => {
  render(
    <>
      <button>Behind</button>
      <Harness />
    </>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  (document.activeElement as HTMLElement).blur();
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  (document.activeElement as HTMLElement).blur();
  await userEvent.tab({ shift: true });
  expect(screen.getByRole("button", { name: "Save" })).toHaveFocus();
});

it("wraps Shift+Tab from the dialog itself", async () => {
  render(<Harness />);
  await userEvent.click(screen.getByRole("button", { name: "Open" }));
  screen.getByRole("dialog").focus();
  await userEvent.tab({ shift: true });
  expect(screen.getByRole("button", { name: "Save" })).toHaveFocus();
});

it("refocuses itself when a busy form becomes interactive again", async () => {
  const onClose = vi.fn();
  let settle: () => void = () => {};
  render(<BusyForm onClose={onClose} work={() => new Promise<void>((resolve) => (settle = resolve))} />);
  await userEvent.click(screen.getByRole("button", { name: "Submit" }));
  // Chromium's focus fixup lands after React's commit, so focus is on body until the next render.
  (document.activeElement as HTMLElement).blur();
  expect(document.body).toHaveFocus();
  await act(async () => settle());
  const dialog = screen.getByRole("dialog", { name: "Close alert" });
  await waitFor(() => expect(dialog).toContainElement(document.activeElement as HTMLElement));
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("leaves keys to a dialog opened after it, even with focus lost", async () => {
  const lower = vi.fn();
  const upper = vi.fn();
  render(
    <>
      <Modal title="Close alert" onClose={lower}>
        <button>Submit</button>
      </Modal>
      <Modal title="Confirm it's you" onClose={upper}>
        <button>Use passkey</button>
      </Modal>
    </>,
  );
  (document.activeElement as HTMLElement).blur();
  await userEvent.keyboard("{Escape}");
  expect(upper).toHaveBeenCalledTimes(1);
  expect(lower).not.toHaveBeenCalled();
  await userEvent.tab();
  const prompt = screen.getByRole("dialog", { name: "Confirm it's you" });
  expect(prompt).toContainElement(document.activeElement as HTMLElement);
});

it("stops Escape at the top dialog, so no later document listener sees it", async () => {
  // A real browser commits the close between document listeners, so the layer below would then
  // read itself as top and close too; jsdom has no such checkpoint, so pin the stop itself.
  const onClose = vi.fn();
  const later = vi.fn();
  render(
    <Modal title="Close alert" onClose={onClose}>
      <button>Submit</button>
    </Modal>,
  );
  document.addEventListener("keydown", later);
  try {
    (document.activeElement as HTMLElement).blur();
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(later).not.toHaveBeenCalled();
  } finally {
    document.removeEventListener("keydown", later);
  }
});
