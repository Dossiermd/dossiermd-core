import { useSyncExternalStore } from "react";
import { subscribeUpgradeRequired, upgradeRequired } from "./clientUpgrade";

/** True while this build is too old for the server (`clientUpgrade.ts`). */
export function useUpgradeRequired(): boolean {
  return useSyncExternalStore(subscribeUpgradeRequired, upgradeRequired, upgradeRequired);
}
