import { afterEach, describe, expect, it, vi } from "vitest";
import fixture from "../../../tests/fixtures/private_omitted_v1.json";
import "./api";
import { BROWSER_BOUNDARY_EVENT } from "./browserSession";
import {
  clearPrivateOmitted,
  hasPrivateOmitted,
  notePrivateLeftOut,
  notePrivateOmitted,
  omittedRead,
  omittedReadShape,
  onPrivateKeyArrived,
  pageLeftPrivateOut,
  PRIVATE_OMITTED_HEADER,
  PRIVATE_OMITTED_MESSAGE,
  privateKeyArrived,
} from "./privateOmitted";

const family = "/families/11111111-2222-3333-4444-555555555555";
const ana = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee";
const ben = "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee";

afterEach(() => clearPrivateOmitted());

describe("reads that left private entries out", () => {
  it("shares the header, the copy and the path rule with the phones", () => {
    expect(PRIVATE_OMITTED_HEADER).toBe(fixture.header);
    expect(PRIVATE_OMITTED_MESSAGE).toBe(fixture.message);
    for (const r of fixture.reads) {
      expect(omittedRead(r.path)).toEqual({ resource: r.resource, memberId: r.member_id });
    }
  });

  it("belongs to the list and the person it was read for", () => {
    notePrivateOmitted(`${family}/lab-panels?member_id=${ana}`, true);
    expect(hasPrivateOmitted(["lab-panels"], ana)).toBe(true);
    expect(hasPrivateOmitted(["lab-panels"], ben)).toBe(false);
    expect(hasPrivateOmitted(["lab-panels"])).toBe(true);
    expect(hasPrivateOmitted(["records"], ana)).toBe(false);
  });

  it("ends when the same read comes back whole, and not when another does", () => {
    notePrivateOmitted(`${family}/records?member_id=${ana}`, true);
    notePrivateOmitted(`${family}/records?member_id=${ana}&limit=1`, false);
    expect(hasPrivateOmitted(["records"], ana)).toBe(true);
    notePrivateOmitted(`${family}/records?member_id=${ana}`, false);
    expect(hasPrivateOmitted(["records"], ana)).toBe(false);
  });

  it("counts a whole family's page for that family only", () => {
    notePrivateOmitted(`${family}/events`, true);
    expect(hasPrivateOmitted(["events"], null, "11111111-2222-3333-4444-555555555555")).toBe(true);
    expect(hasPrivateOmitted(["events"], null, "22222222-2222-3333-4444-555555555555")).toBe(false);
  });

  it("knows which page of a list was short because entries were left out", () => {
    const id = "11111111-2222-3333-4444-555555555555";
    notePrivateOmitted(`${family}/records?limit=200&offset=200`, true);
    expect(pageLeftPrivateOut(id, "records", 200)).toBe(true);
    expect(pageLeftPrivateOut(id, "records", 0)).toBe(false);
    expect(pageLeftPrivateOut(id, "documents", 200)).toBe(false);
  });

  it("keeps the note with the rows it is about, whoever else is read", async () => {
    const read = (who: string, omitted: boolean) => notePrivateLeftOut("records", ana, async () => {
      notePrivateOmitted(`${family}/records?member_id=${who}`, omitted);
      return [1];
    });
    const short = await read(ana, true);
    notePrivateOmitted(`${family}/records?member_id=${ana}`, false);
    expect(short).toEqual({ rows: [1], privateLeftOut: true });
    expect((await read(ben, true)).privateLeftOut).toBe(false);
    expect((await read(ana, false)).privateLeftOut).toBe(false);
  });

  it("keeps one condition page apart from another", () => {
    notePrivateOmitted(`${family}/members/${ana}/hub-data`, true, "hub-1");
    notePrivateOmitted(`${family}/members/${ana}/hub-data`, false, "hub-2");
    expect(hasPrivateOmitted(["hub-data/hub-1"])).toBe(true);
    expect(hasPrivateOmitted(["hub-data/hub-2"])).toBe(false);
  });

  it("stays when the private key arrives, until that list is read again", () => {
    const other = "/families/22222222-2222-3333-4444-555555555555";
    const reread = vi.fn();
    const stop = onPrivateKeyArrived(reread);
    notePrivateOmitted(`${other}/documents`, true);
    privateKeyArrived("11111111-2222-3333-4444-555555555555");
    expect(reread).not.toHaveBeenCalled(); // nothing of that family was short
    notePrivateOmitted(`${family}/records?limit=200`, true);
    notePrivateOmitted(`${family}/events?start=2026-12-01`, true);
    privateKeyArrived("11111111-2222-3333-4444-555555555555");
    stop();
    expect(reread).toHaveBeenCalledTimes(1);
    expect(hasPrivateOmitted(["records"])).toBe(true);
    // A one-row probe says nothing about the list on screen.
    notePrivateOmitted(`${family}/records?limit=1`, false);
    expect(hasPrivateOmitted(["records"])).toBe(true);
    notePrivateOmitted(`${family}/records?limit=200`, false);
    expect(hasPrivateOmitted(["records"])).toBe(false);
    // The page asks for other dates now, so the old address is never read again.
    notePrivateOmitted(`${family}/events?start=2026-12-02`, false);
    expect(hasPrivateOmitted(["events"])).toBe(false);
    expect(hasPrivateOmitted(["documents"])).toBe(true);
  });

  it("knows the same question with other dates or words", () => {
    for (const { before, after, same } of fixture.same_question) {
      expect(omittedReadShape(before) === omittedReadShape(after), `${before} / ${after}`).toBe(same);
    }
  });

  it("is forgotten at sign-out", () => {
    notePrivateOmitted(`${family}/documents`, true);
    window.dispatchEvent(new Event(BROWSER_BOUNDARY_EVENT));
    expect(hasPrivateOmitted(["documents"])).toBe(false);
  });
});
