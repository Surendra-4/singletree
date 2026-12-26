import { describe, expect, it } from "vitest";
import { paneBesideFiles } from "./layout";

describe("the room the files leave the conversation", () => {
  it("is what the rail and the files panel do not take", () => {
    expect(paneBesideFiles(1440, true)).toBe(716);
    expect(paneBesideFiles(1100, true)).toBe(376);
  });

  it("has the rail's width too when the rail is hidden, or a drawer in a tight window", () => {
    expect(paneBesideFiles(1100, false)).toBe(640);
    expect(paneBesideFiles(1099, true)).toBe(639);
    expect(paneBesideFiles(900, true)).toBe(440);
  });
});
