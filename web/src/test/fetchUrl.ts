/** Read a fetch argument as a URL for request assertions and mock routing. */
export function fetchUrl(input: RequestInfo | URL): URL {
  return new URL(typeof input === "object" && "url" in input ? input.url : String(input), window.location.href);
}
