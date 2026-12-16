import type { ReactNode } from "react";
import { RouteFocusFallback, RouteFocusProvider, useRouteFocus } from "@/components/RouteFocus";

function FocusHeading() {
  const { requestHeadingFocus } = useRouteFocus();
  return <button onClick={requestHeadingFocus}>Focus page heading</button>;
}

export function RouteFocusScope({ children }: { children: ReactNode }) {
  return <RouteFocusProvider><RouteFocusFallback /><FocusHeading />{children}</RouteFocusProvider>;
}
