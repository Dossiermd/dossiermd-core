import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { archivePassphraseHeader, archivePassphraseTooShort } from "@/lib/archivePassphrase";

const fixture = JSON.parse(readFileSync(join(process.cwd(), "../tests/fixtures/archive_unlock_v1.json"), "utf8")) as {
  archives: { name: string; typed: string; header: string }[];
  too_short: string[];
  long_enough: string[];
};

describe("archive passphrase", () => {
  it.each(fixture.archives)("sends as a header value: $name", ({ typed, header }) => {
    const sent = new Headers({ "X-Archive-Passphrase": archivePassphraseHeader(typed) }).get("X-Archive-Passphrase");
    expect(sent).toBe(header.replace(/%(21|27|28|29|2A)/g, (escape) => decodeURIComponent(escape)));
  });

  it("counts characters as the server does", () => {
    expect(fixture.too_short.filter((typed) => !archivePassphraseTooShort(typed))).toEqual([]);
    expect(["", ...fixture.long_enough].filter(archivePassphraseTooShort)).toEqual([]);
  });
});
