/**
 * The repository's .env.example, read when the site is built, so the generator always starts
 * from the file the project ships and never from a copy kept by hand.
 *
 * How: url-loader, which Docusaurus already uses for images, turns the file into a data: URL
 * inside the page's JavaScript (no request is made; the text is in the bundle). With no
 * `limit` it always inlines. `!!` switches off every other configured loader for this one
 * import. Docusaurus builds its own Markdown image imports with this same inline syntax, so it
 * runs under the Rspack bundler too.
 *
 * This is the only place that knows how the file is loaded. If the build ever disagrees,
 * replace the import below with one that yields the text, for example
 * `import text from "../../../../../.env.example?raw"` plus a `resourceQuery: /raw/` rule of
 * type `asset/source` in a plugin's configureWebpack, and return `text` from envExampleText().
 * The tests read the file from disk and do not use this module.
 */
import envExampleDataUrl from "!!url-loader?mimetype=text/plain!../../../../../.env.example";

let cached: string | null = null;

export function envExampleText(): string {
  if (cached === null) {
    const base64 = envExampleDataUrl.slice(envExampleDataUrl.indexOf(",") + 1);
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    cached = new TextDecoder("utf-8").decode(bytes);
  }
  return cached;
}
