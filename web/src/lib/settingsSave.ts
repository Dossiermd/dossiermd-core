// Twins: web/src/lib/settingsSave.ts ↔ Android ui/SettingsSaveState.kt ↔ iOS UI/SettingsSaveState.swift.
export type SavePhase = "idle" | "saving" | "saved" | "failed";
export class SettingsSaveState<T> {
  attempted: T | null = null;
  phase: SavePhase = "idle";
  revision = 0;
  private accepted = 0;
  private live = true;
  constructor(public confirmed: T) {}
  begin(value: T): number {
    if (!this.live) throw new Error("Settings owner retired");
    this.attempted = value;
    this.phase = "saving";
    return ++this.revision;
  }
  succeed(revision: number, confirmed: T): void {
    if (!this.live || revision > this.revision || revision <= this.accepted) return;
    this.accepted = revision;
    this.confirmed = confirmed;
    if (revision === this.revision) {
      this.attempted = null;
      this.phase = "saved";
    }
  }
  fail(revision: number): void {
    if (this.live && revision === this.revision && this.accepted < revision)
      this.phase = "failed";
  }
  reconcile(confirmed: T): void {
    if (!this.live) return;
    this.confirmed = confirmed;
    if (this.phase === "saved") this.phase = "idle";
  }
  retire(): void {
    this.live = false;
    ++this.revision;
    this.attempted = null;
    this.phase = "idle";
  }
}

export function withFeatureVisibility(hidden: readonly string[], key: string, visible: boolean): string[] {
  if (visible) return hidden.filter(existing => existing !== key);
  return hidden.includes(key) ? [...hidden] : [...hidden, key];
}

export type FeatureQueueIO = {
  current(): boolean;
  allowed(key: string, visible: boolean): boolean;
  read(): Promise<readonly string[]>;
  patch(hidden: string[]): Promise<readonly string[]>;
};
export class FeatureVisibilityQueue {
  private tail: Promise<void> = Promise.resolve();
  private live = true;
  constructor(private io: FeatureQueueIO) {}
  retire(): void { this.live = false; }
  set(key: string, visible: boolean): Promise<boolean> {
    const check = () => {
      if (!this.live || !this.io.current()) throw new Error("Settings owner retired");
      if (!this.io.allowed(key, visible)) throw new Error("Feature unavailable");
    };
    const job = this.tail.then(async () => {
      check();
      const hidden = await this.io.read();
      check();
      const next = withFeatureVisibility(hidden, key, visible);
      const confirmed = next.length === hidden.length && next.every((v, i) => v === hidden[i])
        ? hidden : await this.io.patch(next);
      check();
      const actual = !confirmed.includes(key);
      if (actual !== visible) throw new Error("Preference not confirmed");
      return actual;
    });
    this.tail = job.then(() => undefined, () => undefined);
    return job;
  }
}
