import { useLayoutEffect, useRef } from "react";

/** Puts a wide chart's newest end in view when it opens and when its range changes. */
export function useNewestInView<T extends HTMLElement>(range: string) {
  const ref = useRef<T>(null);
  useLayoutEffect(() => { if (ref.current) ref.current.scrollLeft = ref.current.scrollWidth; }, [range]);
  return ref;
}
