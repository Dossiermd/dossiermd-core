import { describe, expect, it } from "vitest";
import { readShardDelivery } from "../e2e/shards";

describe("e2e fixture shard delivery", () => {
  it.each([
    ["emitter HTML escapes", String.raw`"Second dose <\/script><\!-- \"after\" the first."`, 'Second dose </script><!-- "after" the first.'],
    ["JavaScript-only escapes", String.raw`"\x3c!--\v"`, "<!--\v"],
    ["backslashes and wrapper-like text", String.raw`"C:\\notes\\file; push( );"`, "C:\\notes\\file; push( );"],
  ])("reads %s as delivered JavaScript", (_name, literal, notes) => {
    const script = `window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];` +
      `window.__DMD_DELIVER__.push(["events",0,{"rows":[{"event_type":"appointment","supplement_id":null,"notes":${literal}}]}]);`;
    expect(readShardDelivery(script)).toEqual(["events", 0, { rows: [
      { event_type: "appointment", supplement_id: null, notes },
    ] }]);
  });

  it("reads boot delivery without depending on push wrapper spacing", () => {
    const script = 'window.__DMD_DELIVER__.push ( ["boot", 0, {"datasets": []}] );';
    expect(readShardDelivery(script)).toEqual(["boot", 0, { datasets: [] }]);
  });
});
