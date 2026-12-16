import { useSyncExternalStore } from "react";
import { getFormatContext, subscribeFormatPreferences } from "./utils";

// Pure subscription, also used by archive viewer components. No account/storage imports.
export function useFormatPreferences() {
  return useSyncExternalStore(subscribeFormatPreferences, getFormatContext, getFormatContext);
}
