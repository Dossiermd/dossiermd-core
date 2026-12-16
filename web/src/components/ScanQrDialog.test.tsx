import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ScanQrDialog } from "./ScanQrDialog";

const mediaDescriptor = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
const detectorDescriptor = Object.getOwnPropertyDescriptor(window, "BarcodeDetector");
afterEach(() => {
  cleanup(); vi.restoreAllMocks();
  if (mediaDescriptor) Object.defineProperty(navigator, "mediaDevices", mediaDescriptor);
  else Reflect.deleteProperty(navigator, "mediaDevices");
  if (detectorDescriptor) Object.defineProperty(window, "BarcodeDetector", detectorDescriptor);
  else Reflect.deleteProperty(window, "BarcodeDetector");
});

it("stops a camera which answers after the scanner unmounts", async () => {
  let answer!: (stream: MediaStream) => void;
  const stop = vi.fn();
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: () => new Promise<MediaStream>(r => { answer = r; }) } });
  const view = render(<ScanQrDialog onResult={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Scan QR" }));
  view.unmount();
  await act(async () => answer({ getTracks: () => [{ stop }] } as unknown as MediaStream));
  expect(stop).toHaveBeenCalledTimes(1);
});

it("discards a detector result after the scanner closes", async () => {
  let answer!: (hits: { rawValue: string }[]) => void;
  let frame!: FrameRequestCallback;
  const detected = vi.fn(() => new Promise<{ rawValue: string }[]>(r => { answer = r; }));
  const onResult = vi.fn();
  const stop = vi.fn();
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: async () => ({ getTracks: () => [{ stop }] }) } });
  Object.defineProperty(window, "BarcodeDetector", { configurable: true, value: class { detect = detected; } });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(window, "requestAnimationFrame").mockImplementation(cb => { frame = cb; return 1; });
  vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => undefined);
  render(<ScanQrDialog onResult={onResult} />);
  fireEvent.click(screen.getByRole("button", { name: "Scan QR" }));
  await waitFor(() => expect(frame).toBeDefined());
  act(() => frame(0));
  await waitFor(() => expect(detected).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("button", { name: "Type or paste code" }));
  await act(async () => answer([{ rawValue: "DC1-0123-4567-89AB-CDEF-GHJK" }]));
  expect(onResult).not.toHaveBeenCalled();
  expect(stop).toHaveBeenCalledTimes(1);
});
