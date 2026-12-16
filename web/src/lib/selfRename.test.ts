import { describe, expect, it, vi } from "vitest";
import { renameSelfInFamilies } from "./selfRename";
import type { Member, Unit } from "./types";

const unit = (id: string) => ({ id, name: id, is_personal: false, role: "owner" }) as Unit;
const member = (id: string, display_name: string, is_self: boolean) => ({ id, display_name, is_self }) as Member;

describe("renameSelfInFamilies", () => {
  it("renames only the self person whose name the server did not change", async () => {
    const members: Record<string, Member[]> = {
      plain: [member("a", "New Name", true), member("b", "Kid", false)],
      sealed: [member("c", "Old Name", true)],
    };
    const updateMember = vi.fn(async () => member("c", "New Name", true));
    await renameSelfInFamilies(
      { listMembers: async id => members[id], updateMember },
      [unit("plain"), unit("sealed")],
      "New Name",
    );
    expect(updateMember).toHaveBeenCalledTimes(1);
    expect(updateMember).toHaveBeenCalledWith("sealed", "c", { display_name: "New Name" });
  });

  it("carries on past a family it cannot reach", async () => {
    const updateMember = vi.fn(async () => member("c", "New Name", true));
    await renameSelfInFamilies(
      {
        listMembers: async id => {
          if (id === "locked") throw new Error("vault_locked");
          return [member("c", "Old", true)];
        },
        updateMember,
      },
      [unit("locked"), unit("open")],
      "New Name",
    );
    expect(updateMember).toHaveBeenCalledWith("open", "c", { display_name: "New Name" });
  });
});
