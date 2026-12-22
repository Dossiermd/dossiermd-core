import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemberAvatar } from "./MemberAvatar";
import * as pendingUploads from "@/lib/pendingUploads";

vi.mock("@/lib/api", () => ({ LOCAL_PHI_CLEARED_EVENT: "dm-local-phi-cleared", api: { getMemberPhoto: vi.fn(() => new Promise(() => {})) } }));

const renderAvatar = (photoScanStatus: string | null, decorative = false) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemberAvatar
        familyId="fam"
        memberId="mem-1"
        name="Jane Doe"
        hasPhoto
        photoScanStatus={photoScanStatus as never}
        decorative={decorative}
      />
    </QueryClientProvider>,
  );

const realCreate = URL.createObjectURL;
const realRevoke = URL.revokeObjectURL;

describe("MemberAvatar pending photo", () => {
  afterEach(() => {
    pendingUploads.clear();
    URL.createObjectURL = realCreate;
    URL.revokeObjectURL = realRevoke;
  });

  it("shows the uploader's local copy while the photo is being checked", async () => {
    URL.createObjectURL = vi.fn(() => "blob:local-photo");
    URL.revokeObjectURL = vi.fn();
    pendingUploads.put("mem-1", new Blob([new Uint8Array([255,216,255])], { type: "image/jpeg" }));
    renderAvatar("pending");
    await waitFor(() => expect((screen.getByRole("img", { name: "Jane Doe" }) as HTMLImageElement).src).toBe("blob:local-photo"));
  });

  it("has no accessible name beside a visible one, with or without a photo", async () => {
    URL.createObjectURL = vi.fn(() => "blob:local-photo");
    URL.revokeObjectURL = vi.fn();
    const generated = renderAvatar(null, true);
    expect(generated.container.querySelector("svg")!.getAttribute("aria-hidden")).toBe("true");
    expect(screen.queryByRole("img")).toBeNull();
    generated.unmount();

    pendingUploads.put("mem-1", new Blob([new Uint8Array([255,216,255])], { type: "image/jpeg" }));
    const photo = renderAvatar("pending", true);
    await waitFor(() => expect(photo.container.querySelector("img")!.getAttribute("alt")).toBe(""));
  });

  it("drops the local copy once the server reports a non-pending status", () => {
    URL.createObjectURL = vi.fn(() => "blob:local-photo");
    URL.revokeObjectURL = vi.fn();
    pendingUploads.put("mem-1", new Blob([new Uint8Array([255,216,255])], { type: "image/jpeg" }));
    renderAvatar("clean");
    expect(pendingUploads.urlFor("mem-1")).toBeNull();
  });
});

it("keeps active local photo bytes out of the image renderer", async () => {
  pendingUploads.put("mem-1", new Blob(["<svg onload='alert(1)'></svg>"], {type: "image/png"}));
  const view = renderAvatar("pending");
  await waitFor(() => expect(view.container.querySelector("img")).toBeNull());
  pendingUploads.clear();
});

describe("GeneratedAvatar provider initials", () => {
  it("drops a provider's title from the initials but keeps the full accessible name", async () => {
    const { GeneratedAvatar } = await import("./GeneratedAvatar");
    const { rerender } = render(<GeneratedAvatar name="Dr Alice Brown" provider />);
    expect(screen.getByRole("img", { name: "Dr Alice Brown" }).textContent).toBe("AB");
    rerender(<GeneratedAvatar name="Dr Alice Brown" />);
    expect(screen.getByRole("img", { name: "Dr Alice Brown" }).textContent).toBe("DA");
  });
});
