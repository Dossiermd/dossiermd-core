// Structural Vite hook types avoid resolving Vite through shared's separate dependency tree.
type Output = { type: "chunk"; isEntry: boolean; name: string; modules: Record<string, unknown> } | { type: "asset" };
export function bundledLicences(moduleIds: Iterable<string>, cssGenerators: string[], title: string): string;
export function thirdPartyLicencesPlugin(options: { title: string; cssGenerators?: string[]; fileName?: string }): {
  name: string;
  apply: "build";
  generateBundle(
    this: { emitFile(asset: { type: "asset"; fileName: string; source: string }): unknown },
    options: unknown,
    bundle: Record<string, Output>,
  ): void;
};
