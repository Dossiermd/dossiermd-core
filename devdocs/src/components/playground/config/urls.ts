/**
 * The parts of Python's `urllib.parse.urlsplit` that the server's start-up checks read, so the
 * lab judges an address the way `app/config.py` does (not the way a browser's `URL` would:
 * `URL` normalises, Python does not). `null` stands for Python raising `ValueError`.
 */

export interface SplitUrl {
  scheme: string;
  netloc: string;
  path: string;
  query: string;
  fragment: string;
  username: string | null;
  password: string | null;
  hostname: string | null;
  /** The raw text after the host's colon, or null when there is none. */
  portText: string | null;
}

const SCHEME_CHARS = /^[A-Za-z][A-Za-z0-9+\-.]*$/;

export function urlsplit(input: string): SplitUrl | null {
  // Python strips leading C0 controls and spaces, and removes tab, CR and LF anywhere.
  let url = input.replace(/^[\x00-\x20]+/, "").replace(/[\t\r\n]/g, "");
  let scheme = "";
  const colon = url.indexOf(":");
  if (colon > 0 && SCHEME_CHARS.test(url.slice(0, colon))) {
    scheme = url.slice(0, colon).toLowerCase();
    url = url.slice(colon + 1);
  }
  let netloc = "";
  if (url.startsWith("//")) {
    let end = url.length;
    for (const c of "/?#") {
      const i = url.indexOf(c, 2);
      if (i >= 0) end = Math.min(end, i);
    }
    netloc = url.slice(2, end);
    url = url.slice(end);
    if (netloc.includes("[") !== netloc.includes("]")) return null;
  }
  let fragment = "";
  const hash = url.indexOf("#");
  if (hash >= 0) {
    fragment = url.slice(hash + 1);
    url = url.slice(0, hash);
  }
  let query = "";
  const q = url.indexOf("?");
  if (q >= 0) {
    query = url.slice(q + 1);
    url = url.slice(0, q);
  }
  const at = netloc.lastIndexOf("@");
  let username: string | null = null;
  let password: string | null = null;
  if (at >= 0) {
    const userinfo = netloc.slice(0, at);
    const c = userinfo.indexOf(":");
    username = c >= 0 ? userinfo.slice(0, c) : userinfo;
    password = c >= 0 ? userinfo.slice(c + 1) : null;
  }
  const hostinfo = at >= 0 ? netloc.slice(at + 1) : netloc;
  let host: string;
  let portText: string | null;
  const open = hostinfo.indexOf("[");
  if (open >= 0) {
    const bracketed = hostinfo.slice(open + 1);
    const close = bracketed.indexOf("]");
    host = close >= 0 ? bracketed.slice(0, close) : bracketed;
    const after = close >= 0 ? bracketed.slice(close + 1) : "";
    const c = after.indexOf(":");
    portText = c >= 0 ? after.slice(c + 1) : "";
  } else {
    const c = hostinfo.indexOf(":");
    host = c >= 0 ? hostinfo.slice(0, c) : hostinfo;
    portText = c >= 0 ? hostinfo.slice(c + 1) : "";
  }
  return {
    scheme,
    netloc,
    path: url,
    query,
    fragment,
    username,
    password,
    hostname: host ? host.toLowerCase() : null,
    portText: portText ? portText : null,
  };
}

/** Python's `SplitResult.port`: a number, null when absent, or "error" where it raises. */
export function urlPort(parts: SplitUrl): number | null | "error" {
  if (parts.portText === null) return null;
  if (!/^[0-9]+$/.test(parts.portText)) return "error";
  const port = Number(parts.portText);
  return port <= 65535 ? port : "error";
}
