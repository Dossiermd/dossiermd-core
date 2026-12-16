// Twins: Android ui/DeviceIdentity.kt ↔ ios/DossierMD/UI/DeviceIdentity.swift.
// Exact copy vectors: deviceIdentity.test.ts ↔ DeviceIdentityTest.kt ↔ DeviceIdentityTests.swift.
export function deviceIpLine(ip: string | null | undefined, source: string | null | undefined): string {
  if (!ip) return "IP unavailable";
  if (source === "tailnet") return `Tailnet IP ${ip}`;
  if (source === "direct" || source === "caddy" || source === "app_platform") return `IP ${ip}`;
  return "IP unavailable";
}

export function deviceReference(id: string): string {
  return id.replaceAll("-", "").toLowerCase().slice(-8);
}

export function deviceSoftwareLine(os: string | null | undefined, browser: string | null | undefined): string {
  if (os && browser) return `${browser} on ${os}`;
  return browser || os || "OS/browser unavailable";
}

// Only successfully loaded active rows participate; labels are exact user-controlled hints.
export function deviceRowReference(
  device: { id: string; label: string }, rows: readonly { id: string; label: string }[],
): string | null {
  const peers = rows.filter((row) => row.label === device.label);
  if (peers.length < 2) return null;
  const reference = deviceReference(device.id);
  return peers.some((row) => row.id !== device.id && deviceReference(row.id) === reference)
    ? device.id.toLowerCase() : reference;
}
