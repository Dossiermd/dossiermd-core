/**
 * The recipient page's keys for a device-sealed copy (ADR-0061), shared by the report
 * and document landings. The link key comes from the captured fragment (`clientKey()`); the
 * password is turned into `pw_root` and `auth` in a Web Worker, and only `auth` is ever sent
 * (as `x-share-auth`). Everything lives in this component's memory and is wiped on unmount or
 * a wrong password: never storage, never a URL, never a log.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { derivePasswordKeys } from "./outwardKdf";
import { expectedFlags, openSealedCopy, plausibleSharePassword } from "./outwardOpen";
import { parseLinkKey, supportedKdfParams, type OutwardPurpose } from "./outwardSeal";
import { b64uDecode, b64uEncode, zeroizeBytes } from "./tnoCrypto";

export interface SealedMeta {
  sealed?: boolean | null;
  needs_link_key?: boolean | null;
  kdf?: { salt: string; params: string } | null;
}

interface Held {
  pwRoot: Uint8Array;
  auth: string;
}

export function useSealedKeys(meta: SealedMeta | undefined, clientKey: () => string | null) {
  const needsKey = !!meta?.needs_link_key;
  const kLink = useRef<Uint8Array | null>(null);
  if (needsKey && kLink.current === null) kLink.current = parseLinkKey(clientKey());
  const held = useRef<Held | null>(null);
  const [unlock, setUnlock] = useState(0);
  const [deriving, setDeriving] = useState(false);
  const [wrongPassword, setWrongPassword] = useState(false);

  const forget = useCallback(() => {
    zeroizeBytes(held.current?.pwRoot);
    held.current = null;
  }, []);
  useEffect(
    () => () => {
      forget();
      zeroizeBytes(kLink.current);
      kLink.current = null;
    },
    [forget],
  );

  const kdf = meta?.kdf ?? null;
  const missingKey = needsKey && kLink.current === null;
  const unsupported = !!kdf && !supportedKdfParams(kdf.params);
  const needsPassword = !!kdf && held.current === null;

  const submitPassword = useCallback(
    async (password: string) => {
      if (!kdf) return;
      forget();
      if (!plausibleSharePassword(password)) {
        setWrongPassword(true);
        return;
      }
      setDeriving(true);
      try {
        const keys = await derivePasswordKeys(password, b64uDecode(kdf.salt));
        zeroizeBytes(keys.pwMaster);
        held.current = { pwRoot: keys.pwRoot, auth: b64uEncode(keys.auth) };
        zeroizeBytes(keys.auth);
        setWrongPassword(false);
        setUnlock((n) => n + 1);
      } catch {
        setWrongPassword(true);
      } finally {
        setDeriving(false);
      }
    },
    [kdf, forget],
  );

  /** Fetch one envelope with the proof (if any) and open it in memory. A 401 means the
   *  password was wrong: the held keys are wiped and the gate shows again. */
  const open = useCallback(
    async (fetchEnvelope: (auth?: string) => Promise<Uint8Array>, allowed: readonly OutwardPurpose[]) => {
      if (!meta) throw new Error("no meta");
      const keys = held.current;
      let envelope: Uint8Array;
      try {
        envelope = await fetchEnvelope(keys?.auth);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          forget();
          setWrongPassword(true);
          setUnlock((n) => n + 1);
        }
        throw err;
      }
      return openSealedCopy({
        envelope,
        allowed,
        flags: expectedFlags(meta),
        kLink: kLink.current,
        pwRoot: keys?.pwRoot ?? null,
      });
    },
    [meta, forget],
  );

  return {
    missingKey,
    unsupported,
    needsPassword,
    wrongPassword,
    deriving,
    unlock,
    ready: !missingKey && !unsupported && !needsPassword,
    submitPassword,
    open,
  };
}
