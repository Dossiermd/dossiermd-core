import { describe, expect, it } from "vitest";
import { UNSAFE_API_PATH, assertSafeApiPath } from "./api";

// An id that is `.` or `..` (or a `%2e` spelling) would resolve the request to another endpoint.
describe("assertSafeApiPath", () => {
  it.each(["/admin/admins/..", "/admin/admins/../flags", "/admin/users/./erase", "/admin/users/%2E%2e/erase",
    "/admin/users/a\\b"])("refuses %s", (path) => {
    expect(() => assertSafeApiPath(path)).toThrow(UNSAFE_API_PATH);
  });

  it.each(["/admin/admins/5e2c", "/admin/users?q=..", "/admin/users/a.b/erase", "/admin/feature-flags"])("lets %s through", (path) => {
    expect(() => assertSafeApiPath(path)).not.toThrow();
  });
});
