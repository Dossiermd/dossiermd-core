// Types for the inline-loader import in envExample.ts: url-loader exports a data: URL string.
declare module "!!url-loader?*" {
  const dataUrl: string;
  export default dataUrl;
}
