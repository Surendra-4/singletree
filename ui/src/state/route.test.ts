import { describe, expect, it } from "vitest";
import { hashOf, isAdminPath, routeOf } from "./route";

describe("the address", () => {
  it("shows the admin page at /admin and nowhere else", () => {
    for (const path of ["/admin", "/admin/"]) expect(isAdminPath(path)).toBe(true);
    for (const path of ["/", "/admins", "/admin/users", "/x/admin"]) {
      expect(isAdminPath(path)).toBe(false);
    }
  });

  it("opens on a new session when it names nothing", () => {
    for (const hash of ["", "#", "#/", "#/new"]) expect(routeOf(hash)).toEqual({ view: "new" });
  });

  it("names the memory page", () => {
    expect(hashOf({ view: "memory" })).toBe("#/memory");
    expect(routeOf("#/memory")).toEqual({ view: "memory" });
  });

  it("names a session, whatever characters its id has", () => {
    for (const id of ["ses_1", "a/b c%"]) {
      expect(routeOf(hashOf({ view: "session", id }))).toEqual({ view: "session", id });
    }
  });

  it("is missing when it names no place", () => {
    for (const hash of ["#/nope", "#/s", "#/s/", "#/s/ses_1/files", "#main"]) {
      expect(routeOf(hash)).toEqual({ view: "missing" });
    }
  });

  it("is missing when its session id cannot be read", () => {
    for (const hash of ["#/s/%", "#/s/ses_1%2", "#/s/%ff"]) {
      expect(routeOf(hash)).toEqual({ view: "missing" });
    }
  });
});
