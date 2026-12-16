import { useEffect, useReducer, useRef } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, sessionEpoch } from "@/lib/api";
import { SettingsSaveState } from "@/lib/settingsSave";
import type { Me, UnitUsage } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";
import { useUnit } from "@/providers/UnitProvider";
import { useUnitRole } from "@/lib/roles";

export type SaveScope = "account" | "family" | "device";
// Twins: Android SettingsSaveControl's shared Mutex ↔ iOS SettingsSaveQueue.
export type SettingsSaveQueue = { tail: Promise<void> };

/** Overlapping controls enqueue at selection time, preserving intent order across fields. */
export function useSettingsSave<T>({ ownerKey, confirmed, write, scope, queue }: {
  ownerKey: string; confirmed: T; write: (value: T, current: () => boolean) => Promise<T>; scope: SaveScope;
  queue?: SettingsSaveQueue;
}) {
  const [, redraw] = useReducer(n => n + 1, 0);
  const owner = useRef<{
    key: string; state: SettingsSaveState<T>; authority: T; live: boolean; mount: number;
    tail: Promise<void>; write: typeof write;
  } | null>(null);
  if (!owner.current || owner.current.key !== ownerKey) {
    if (owner.current) { owner.current.live = false; owner.current.state.retire(); }
    owner.current = { key: ownerKey, state: new SettingsSaveState(confirmed), authority: confirmed,
      live: true, mount: 0, tail: Promise.resolve(), write };
  }
  const box = owner.current;
  box.write = write;
  if (!Object.is(box.authority, confirmed)) {
    box.authority = confirmed;
    if (!Object.is(box.state.confirmed, confirmed)) box.state.reconcile(confirmed);
  }
  useEffect(() => {
    box.live = true;
    return () => { box.live = false; ++box.mount; };
  }, [box]);
  function select(value: T) {
    if (!box.live || owner.current !== box) return;
    const revision = box.state.begin(value);
    const mount = box.mount, write = box.write, serial = queue ?? box;
    const current = () => box.live && box.mount === mount && owner.current === box;
    redraw();
    serial.tail = serial.tail.then(async () => {
      if (!current()) return;
      try {
        const receipt = await write(value, current);
        if (!current()) return;
        box.state.succeed(revision, receipt);
      } catch {
        if (!current()) return;
        box.state.fail(revision);
      }
      redraw();
    });
    return serial.tail;
  }
  return {
    value: box.state.phase === "saving" ? box.state.attempted! : box.state.confirmed,
    attempted: box.state.attempted,
    phase: box.state.phase,
    scope,
    select,
    retry: () => { if (box.state.attempted !== null) return select(box.state.attempted); },
  };
}

type ProfilePatch = Parameters<typeof api.updateProfile>[0];
export function useProfileSetting<K extends keyof ProfilePatch & keyof Me, T>(
  field: K, fallback: T, toWire: (value: T) => ProfilePatch[K] = value => value as ProfilePatch[K],
  queue?: SettingsSaveQueue,
) {
  const { user, saveSettingsProfile } = useAuth();
  const confirmed = (user?.[field] ?? fallback) as T;
  return useSettingsSave({
    ownerKey: `${user?.id}:${sessionEpoch()}`, scope: "account", confirmed, queue,
    write: async (value: T) => {
      if (!saveSettingsProfile) throw new Error("Settings owner unavailable");
      const patch = { [field]: toWire(value) } as ProfilePatch;
      const me = await saveSettingsProfile(patch);
      if ((me[field] ?? fallback) !== value) throw new Error("Preference not confirmed");
      return (me[field] ?? fallback) as T;
    },
  });
}

type UnitPatch = Parameters<typeof api.updateUnit>[1];
// Usage is a full snapshot: different family fields must also serialize PATCH + read.
const familyWrites = new WeakMap<QueryClient, Map<string, Promise<void>>>();
function enqueueFamily<T>(qc: QueryClient, owner: string, write: () => Promise<T>): Promise<T> {
  let queues = familyWrites.get(qc);
  if (!queues) { queues = new Map(); familyWrites.set(qc, queues); }
  const job = (queues.get(owner) ?? Promise.resolve()).then(write);
  const tail = job.then(() => {}, () => {});
  queues.set(owner, tail);
  void tail.then(() => { if (queues.get(owner) === tail) queues.delete(owner); });
  return job;
}
/** UnitOut does not echo preferences: only a fresh successful usage read confirms them. */
export function useFamilySetting<K extends keyof UnitPatch & keyof UnitUsage>(
  field: K, confirmed: NonNullable<UnitUsage[K]>,
) {
  const { user } = useAuth();
  const { activeUnit } = useUnit();
  const { canManage } = useUnitRole();
  const qc = useQueryClient();
  const epoch = sessionEpoch();
  const key = `${user?.id}:${epoch}:${activeUnit?.id}`;
  const authority = useRef({ key, canManage });
  authority.current = { key, canManage };
  return useSettingsSave({
    ownerKey: key, scope: "family", confirmed,
    write: (value, mounted) => enqueueFamily(qc, key, async () => {
      const family = activeUnit?.id;
      const current = () => mounted() && epoch === sessionEpoch() && authority.current.key === key && authority.current.canManage;
      if (!family || !current()) throw new Error("Settings owner retired");
      await api.updateUnit(family, { [field]: value } as UnitPatch);
      if (!current()) throw new Error("Settings owner retired");
      await qc.cancelQueries({ queryKey: ["usage", family] });
      if (!current()) throw new Error("Settings owner retired");
      const usage = await api.unitUsage(family);
      if (!current()) throw new Error("Settings owner retired");
      qc.setQueryData(["usage", family], usage);
      if (usage[field] !== value) throw new Error("Preference not confirmed");
      if (field === "preferred_taxonomy") void qc.invalidateQueries({ queryKey: ["condition-catalog", family] });
      return usage[field] as NonNullable<UnitUsage[K]>;
    }),
  });
}
