import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";

/** Focus and reveal the existing canonical source card after its dataset renders. */
export function useOriginalTarget(parameter: "record" | "item", ready: boolean) {
  const [params] = useSearchParams();
  const id = params.get(parameter);
  useEffect(() => {
    if (!ready || !id) return;
    const card = document.getElementById(`${parameter}-${id}`);
    if (!card) return;
    card.focus({ preventScroll: true });
    card.scrollIntoView?.({ block: "center" });
  }, [id, parameter, ready]);
}
