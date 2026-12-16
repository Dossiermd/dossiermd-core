import { useEffect, useMemo } from "react";
import { LOCAL_PHI_CLEARED_EVENT } from "./api";

/** A file handoff belongs to the view/session that requested it, including its async classifier. */
export function useFileSaveOwner(identity: string): () => boolean {
  const owner = useMemo(() => ({ active: true }), [identity]);
  useEffect(() => {
    owner.active = true;
    const clear = () => { owner.active = false; };
    window.addEventListener(LOCAL_PHI_CLEARED_EVENT, clear);
    return () => { clear(); window.removeEventListener(LOCAL_PHI_CLEARED_EVENT, clear); };
  }, [owner]);
  return () => owner.active;
}
