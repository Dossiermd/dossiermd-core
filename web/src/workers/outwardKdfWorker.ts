/**
 * Dedicated worker for the sealed-link password layer (ADR-0061): Argon2id (19 MiB, t=2)
 * runs here so the public page stays responsive. The password arrives by `postMessage` from the
 * same page and is never stored, logged or sent anywhere; only the derived keys go back.
 */
import { passwordKeys } from "../lib/outwardSeal";

interface KdfRequest {
  id: number;
  password: string;
  salt: Uint8Array;
}

const scope = globalThis as unknown as {
  onmessage: ((ev: MessageEvent<KdfRequest>) => void) | null;
  postMessage: (msg: unknown) => void;
};

scope.onmessage = (ev: MessageEvent<KdfRequest>) => {
  const { id, password, salt } = ev.data;
  passwordKeys(password, salt).then(
    (keys) => scope.postMessage({ id, ok: true, keys }),
    () => scope.postMessage({ id, ok: false }),
  );
};
