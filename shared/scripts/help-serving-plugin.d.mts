// Structural Vite hook types avoid resolving Vite through shared's separate dependency tree.
import type { ServerResponse } from "node:http";
type Middleware = (request: { url?: string; method?: string }, response: ServerResponse, next: (error?: unknown) => void) => void;
type Server = {
  middlewares: { use(handler: Middleware): unknown };
  watcher: { on(event: string, listener: (file: string) => void): unknown; off(event: string, listener: (file: string) => void): unknown };
  httpServer?: { once(event: string, listener: () => void): unknown } | null;
};
export function helpServingPlugin(options: { surface: "patient" | "site" }): {
  name: string;
  configResolved(config: { root: string; build: { outDir: string } }): void;
  buildStart(): void;
  configureServer(server: Server): void;
  configurePreviewServer(server: Pick<Server, "middlewares">): void;
  generateBundle(this: { emitFile(asset: { type: "asset"; fileName: string; source: string }): unknown }): void;
};
