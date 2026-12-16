import { describe, expect, it } from "vitest";
import { decodeExplanation } from "~/data/recordExplanations";
import { DATASET_KEYS } from "~/data/contract";
import { FIXTURES, FIXTURE_MANIFEST, FIXTURE_PREVIEWS } from "./fixtures";

/**
 * The fixtures stand in for a real archive, so what matters is that they keep its
 * INVARIANTS — the ones the data layer and every section rely on. (Their field types are
 * checked at compile time by `fixtures.ts`; these are the things a type can't say.)
 */
describe("the fixture archive", () => {
  it("resolves every hub_data row four ways, onto a person and (for a template hub) a record", () => {
    const byHub = new Map<string, string[]>();
    const people = new Set(FIXTURES.members.map((m) => m.id));
    for (const row of FIXTURES.hub_data) {
      byHub.set(row.hub.id, [...(byHub.get(row.hub.id) ?? []), row.window]);
      // rows are {hub, window, data} — the person lives on the hub.
      expect(people.has(row.hub.member_id)).toBe(true);
      expect(Object.keys(row).sort()).toEqual(["data", "hub", "window"]);
      expect(row.data.tiles.map((t) => t.tile_id).sort()).toEqual(row.hub.tiles.map((t) => t.id).sort());
      if (row.hub.record_id) expect(FIXTURES.records.some((r) => r.id === row.hub.record_id)).toBe(true);
    }
    for (const windows of byHub.values()) expect(windows.sort()).toEqual(["1y", "30d", "90d", "all"]);
    // A journal's TEXT never rides a hub payload — the fixture must not model it.
    expect(JSON.stringify(FIXTURES.hub_data)).not.toContain('"text":"Aura');
  });

  it("covers every dataset key, with rows", () => {
    expect(Object.keys(FIXTURES).sort()).toEqual([...DATASET_KEYS].sort());
    const empty = Object.entries(FIXTURES).filter(([, rows]) => rows.length === 0);
    expect(empty.map(([key]) => key)).toEqual([]);
  });

  it("ships a valid dated lab comparison with all three literal outcomes and resolvable originals", () => {
    const row = FIXTURES.record_explanations.map(decodeExplanation).find(row => row?.result.comparison);
    expect(row, "the assembled archive must carry the comparison, not only injected tests").toBeTruthy();
    const result = row!.result;
    const [current, earlier] = result.sources;
    expect(earlier.occurred_on! < current.occurred_on!).toBe(true);
    expect(earlier.member_id).toBe(current.member_id);
    expect(result.comparison!.items.map(item => [item.label, item.status, item.reason])).toEqual([
      ["hdl", "same", null],
      ["ldl", "cannot_compare", "not_recorded_in_selection"],
      ["total_cholesterol", "changed", null],
    ]);
    for (const source of result.sources) {
      const panel = FIXTURES.lab_panels.find(panel => panel.id === source.source.id)!;
      expect(panel).toBeTruthy();
      expect(source.source.kind).toBe("lab_panel");
      expect(panel.member_id).toBe(source.member_id);
      expect(panel.collected_on).toBe(source.occurred_on);
      expect(source.canonical.results).toEqual(panel.results);
    }
    for (const item of result.comparison!.items) {
      expect(item.left_evidence_ids.every(id => earlier.blocks.some(block => block.id === id))).toBe(true);
      expect(item.right_evidence_ids.every(id => current.blocks.some(block => block.id === id))).toBe(true);
    }
    const saved = FIXTURES.record_explanations.map(decodeExplanation).find(row => row?.result.saved_question_indices?.length)!;
    expect(saved.result.historical).toBe(true);
    expect(saved.result.statements[saved.result.saved_question_indices![0]].section).toBe("questions");
  });

  it("has one self, unique people and unique slugs", () => {
    const members = FIXTURES.members;
    expect(members.filter((m) => m.is_self)).toHaveLength(1);
    expect(new Set(members.map((m) => m.id)).size).toBe(members.length);
    expect(new Set(members.map((m) => m.slug)).size).toBe(members.length);
  });

  it("never points a row at a person the archive doesn't carry", () => {
    const ids = new Set(FIXTURES.members.map((m) => m.id));
    const orphans: string[] = [];
    for (const [key, rows] of Object.entries(FIXTURES)) {
      for (const row of rows as { member_id?: string | null }[]) {
        if (row.member_id && !ids.has(row.member_id)) orphans.push(`${key}:${row.member_id}`);
      }
    }
    expect(orphans).toEqual([]);
  });

  it("gives every row a unique id", () => {
    const seen = new Set<string>();
    const duplicates: string[] = [];
    for (const rows of Object.values(FIXTURES)) {
      for (const row of rows as { id?: string }[]) {
        if (!row.id) continue;
        if (seen.has(row.id)) duplicates.push(row.id);
        seen.add(row.id);
      }
    }
    expect(duplicates).toEqual([]);
  });

  // A raw file's archive name is opaque — `documents/<member UUID>/<document UUID>.<safe
  // suffix>` and `photos/<member UUID>.<safe suffix>` — so no uploaded name or slug reaches a path.
  it("files live under their person's folder", () => {
    for (const doc of FIXTURES.documents) {
      // Only a file the archive holds no bytes for (still being checked, or removed
      // by the check, at export) rides without a path — and the emitter says so.
      if (doc.scan_status === "pending" || doc.scan_status === "blocked") {
        expect(doc.file_path).toBeNull();
        expect(doc.file_available).toBe(false);
        continue;
      }
      expect(doc.file_path).toMatch(new RegExp(`^documents/${doc.member_id}/${doc.id}\\.[a-z]+$`));
    }
    expect(FIXTURES.documents.filter((d) => d.file_path === null).map((d) => d.scan_status).sort())
      .toEqual(["blocked", "pending"]);
    for (const member of FIXTURES.members) {
      if (member.photo_path) expect(member.photo_path).toBe(`photos/${member.id}.png`);
    }
  });

  it("previews name real documents, and say so when there is none", () => {
    const docs = new Set(FIXTURES.documents.map((d) => d.id));
    for (const [docId, preview] of Object.entries(FIXTURE_PREVIEWS)) {
      expect(docs.has(docId)).toBe(true);
      if ("path" in preview) expect(preview.path).toMatch(/^viewer\/previews\/.+\.png$/);
      else expect(preview.skipped).toBeTruthy();
    }
  });

  it("carries a feature snapshot with something switched off and something hidden", () => {
    const context = FIXTURE_MANIFEST.viewer_context!;
    expect(Object.values(context.flags)).toContain(false);
    expect(context.hidden_features.length).toBeGreaterThanOrEqual(2);
    // One starred hub this archive can open, one it cannot.
    const titles = new Set(FIXTURES.records.map((r) => r.id));
    expect(context.favorite_hubs.some((id) => titles.has(id))).toBe(true);
    expect(context.favorite_hubs.some((id) => !titles.has(id))).toBe(true);
  });

  it("never claims a field the emitter doesn't write", () => {
    // COMPILE-TIME half: each of these reads is a type error today, and `@ts-expect-error`
    // fails the build if one stops being one — i.e. if a server-derived field creeps back
    // into a row type and a section starts rendering `undefined`. See ./datasets.ts.
    // @ts-expect-error members carry `photo_path`; `has_photo` is not exported
    void FIXTURES.members[0].has_photo;
    // @ts-expect-error the login is about the account, not the person
    void FIXTURES.members[0].user_id;
    // @ts-expect-error starring a metric is a per-user nav preference
    void FIXTURES.metric_ranges[0].favorite;
    // @ts-expect-error folder tags are not exported
    void FIXTURES.documents[0].tags;
    // @ts-expect-error the parse pipeline's candidate count is not exported
    void FIXTURES.documents[0].extracted_count;
    // @ts-expect-error derived by a grouped query at request time, and still not exported
    void FIXTURES.collections[0].size_bytes;
    // @ts-expect-error nothing offline can recompute "today"
    void FIXTURES.supplements[0].taken_today;
    // @ts-expect-error as above
    void FIXTURES.supplements[0].doses_today;
    // @ts-expect-error as above
    void FIXTURES.supplements[0].course_complete;
    // @ts-expect-error as above — `isDueToday` works it out from the schedule instead
    void FIXTURES.supplements[0].due_today;
    // @ts-expect-error live-only: the viewer derives history from the archive window
    void FIXTURES.supplements[0].adherence_availability;
    // @ts-expect-error a session's within-day order is not exported
    void FIXTURES.workouts[0].position;
    // @ts-expect-error the archive carries `meal_photo_path`; the server id resolves to nothing
    void FIXTURES.food_entries[0].meal_photo_id;

    // RUNTIME half: the fixtures must not invent them either — they stand in for a real
    // archive, so a section written against them has to work against one.
    const absent: [object, string][] = [
      [FIXTURES.members[0], "has_photo"],
      [FIXTURES.members[0], "user_id"],
      [FIXTURES.metric_ranges[0], "favorite"],
      [FIXTURES.documents[0], "tags"],
      [FIXTURES.documents[0], "extracted_count"],
      [FIXTURES.collections[0], "size_bytes"],
      [FIXTURES.supplements[0], "taken_today"],
      [FIXTURES.supplements[0], "doses_today"],
      [FIXTURES.supplements[0], "course_complete"],
      [FIXTURES.supplements[0], "due_today"],
      [FIXTURES.supplements[0], "adherence_availability"],
      [FIXTURES.workouts[0], "position"],
      // Optional in the contract, but computed per request and never in a shard.
      [FIXTURES.stand_tests[0], "peak_delta"],
      [FIXTURES.stand_tests[0], "sustained_delta"],
    ];
    expect(absent.filter(([row, field]) => field in row)).toEqual([]);
  });

  it("exercises the rules the report and the loader are written against", () => {
    expect(FIXTURES.records.some((r) => r.exclude_from_processing)).toBe(true);
    expect(FIXTURES.supplements.some((s) => s.exclude_from_processing)).toBe(true);
    expect(FIXTURES.workouts.some((w) => w.route === null && w.has_route)).toBe(true);
    expect(FIXTURES.documents.some((d) => d.collection_id)).toBe(true);
    // A study linked to a same-person record, a slice linked to it directly (listed
    // once) and a private linked file (shown in the person's own copy).
    const study = FIXTURES.collections[0];
    const [linked] = study.linked_record_ids ?? [];
    const record = FIXTURES.records.find((r) => r.id === linked);
    expect(record?.member_id).toBe(study.member_id);
    expect(FIXTURES.documents.some((d) => d.collection_id === study.id && d.linked_record_ids.includes(linked))).toBe(true);
    expect(FIXTURES.documents.some((d) => d.exclude_from_processing && d.linked_record_ids.includes(linked))).toBe(true);
  });

  it("keeps measurements_daily an exact roll-up of the readings", () => {
    // A port of `daily_buckets` (app/export/viewer.py): if this drifts, every wide chart
    // in the viewer is drawing numbers that aren't in the archive.
    const groups = new Map<string, number[]>();
    for (const m of FIXTURES.measurements) {
      const key = [
        m.member_id,
        m.metric_type,
        m.custom_metric ?? "",
        m.unit ?? "",
        m.measured_at.slice(0, 10),
      ].join("|");
      (groups.get(key) ?? groups.set(key, []).get(key)!).push(m.value);
    }
    expect(FIXTURES.measurements_daily).toHaveLength(groups.size);
    for (const bucket of FIXTURES.measurements_daily) {
      const key = [
        bucket.member_id,
        bucket.metric_type,
        bucket.custom_metric ?? "",
        bucket.unit ?? "",
        bucket.day,
      ].join("|");
      const values = groups.get(key)!;
      expect(bucket.count).toBe(values.length);
      expect(bucket.min).toBe(Math.min(...values));
      expect(bucket.max).toBe(Math.max(...values));
      expect(bucket.total).toBeCloseTo(
        values.reduce((a, b) => a + b, 0),
        6,
      );
      expect(bucket.first).toBe(values[0]);
      expect(bucket.last).toBe(values[values.length - 1]);
    }
  });
});
