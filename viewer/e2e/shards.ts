import { runInNewContext } from "node:vm";

/** Read one trusted fixture shard's delivery, including boot payloads. */
export function readShardDelivery<T>(text: string): [string, number, T] {
  const window = { __DMD_DELIVER__: [] as [string, number, T][] };
  // Like the viewer loader, receive the executed script's push, not a JSON substring.
  runInNewContext(text, { window });
  if (window.__DMD_DELIVER__.length !== 1) throw new Error("Expected one fixture shard delivery");
  return window.__DMD_DELIVER__[0];
}
