/**
 * Runs the sealed-link password layer (`passwordKeys`) in a dedicated Web Worker when the
 * browser has one, else in the page (tests, very old browsers). Nothing is kept: the worker is
 * terminated after one derivation.
 */
import { passwordKeys, type PasswordKeys } from "./outwardSeal";

export async function derivePasswordKeys(password: string, salt: Uint8Array): Promise<PasswordKeys> {
  if (typeof Worker !== "function") return passwordKeys(password, salt);
  let worker: Worker;
  try {
    worker = new Worker(new URL("../workers/outwardKdfWorker.ts", import.meta.url), { type: "module" });
  } catch {
    return passwordKeys(password, salt);
  }
  try {
    return await new Promise<PasswordKeys>((resolve, reject) => {
      worker.onmessage = (ev: MessageEvent<{ ok: boolean; keys?: PasswordKeys }>) => {
        if (ev.data.ok && ev.data.keys) resolve(ev.data.keys);
        else reject(new Error("password derivation failed"));
      };
      worker.onerror = () => reject(new Error("password derivation failed"));
      worker.postMessage({ id: 1, password, salt });
    });
  } finally {
    worker.terminate();
  }
}
