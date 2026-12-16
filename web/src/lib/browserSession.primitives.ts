import { vi } from "vitest";

/** Browser primitives shared across real coordinator instances, including different realms. */
export function browserPrimitives(backing?: Storage) {
  const data = new Map<string, string>();
  const storage: Storage = backing ?? { get length() { return data.size; }, clear: () => data.clear(),
    key: (i) => [...data.keys()][i] ?? null, getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => { data.set(k, String(v)); }, removeItem: (k) => { data.delete(k); } };
  const tabs = new Set<EventTarget>();
  function tab() {
    const events = new EventTarget(); tabs.add(events);
    const changed = (key: string | null, run: () => void) => {
      run();
      for (const other of tabs) if (other !== events) queueMicrotask(() => other.dispatchEvent(new StorageEvent("storage", { key })));
    };
    return { events, storage: { get length() { return storage.length; }, key: (i: number) => storage.key(i),
      getItem: (k: string) => storage.getItem(k), setItem: (k: string, v: string) => changed(k, () => storage.setItem(k, v)),
      removeItem: (k: string) => changed(k, () => storage.removeItem(k)), clear: () => changed(null, () => storage.clear()) } as Storage };
  }
  const queues = new Map<string, { tail: Promise<unknown>; queued: number; held: boolean }>();
  const lockEvents: string[] = [];
  const locks = { request: vi.fn((name: string, opts: LockOptions, run: (lock: Lock | null) => Promise<unknown>) => {
    if (opts.ifAvailable && (opts.signal || opts.steal)) return Promise.reject(new DOMException("Incompatible lock options", "NotSupportedError"));
    let queue = queues.get(name);
    if (!queue) { queue = { tail: Promise.resolve(), queued: 0, held: false }; queues.set(name, queue); }
    const state = queue;
    if (opts.ifAvailable && state.queued > 0) return Promise.resolve(run(null));
    state.queued++;
    const result = state.tail.then(async () => {
      if (opts.signal?.aborted) { state.queued--; throw new DOMException("Aborted", "AbortError"); }
      state.held = true; lockEvents.push("acquire");
      try { return await run({ name, mode: "exclusive" } as Lock); }
      finally { state.queued--; state.held = false; lockEvents.push("release"); }
    });
    state.tail = result.catch(() => {});
    return result;
  }) } as unknown as LockManager;
  let delayBroadcast = false;
  const deliveries: { recipient: object; deliver: () => void }[] = [];
  const channels = new Set<{ name: string; onmessage: ((e: MessageEvent) => void) | null }>();
  const messages: unknown[] = [];
  const channel = (name: string) => {
    const c = { name, onmessage: null as ((e: MessageEvent) => void) | null,
      postMessage: (value: unknown) => {
        messages.push(value);
        for (const other of channels) if (other !== c && other.name === name) {
          const deliver = () => { if (channels.has(other)) other.onmessage?.({ data: value } as MessageEvent); };
          if (delayBroadcast && (value as { kind: string }).kind === "refresh") deliveries.push({ recipient: other, deliver }); else deliver();
        }
      }, close: () => { channels.delete(c); } };
    channels.add(c); return c as BroadcastChannel;
  };
  return { storage, tab, locks, channel, lockEvents, messages, isLocked: (name: string) => queues.get(name)?.held ?? false,
    delayBroadcasts: () => { delayBroadcast = true; },
    deliverBroadcastsTo: (recipient: BroadcastChannel) => {
      for (let i = 0; i < deliveries.length;) {
        if (deliveries[i].recipient === recipient) deliveries.splice(i, 1)[0].deliver(); else i++;
      }
    },
    deliverBroadcasts: () => { delayBroadcast = false; for (const { deliver } of deliveries.splice(0)) deliver(); } };
}
