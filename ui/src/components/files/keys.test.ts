import { describe, expect, it } from "vitest";
import { stepTo } from "./keys";

describe("the arrow keys in a list", () => {
  it("move one row and stop at the ends", () => {
    expect(stepTo("ArrowDown", 0, 3)).toBe(1);
    expect(stepTo("ArrowDown", 2, 3)).toBe(2);
    expect(stepTo("ArrowUp", 2, 3)).toBe(1);
    expect(stepTo("ArrowUp", 0, 3)).toBe(0);
  });

  it("go to the first and the last row with Home and End", () => {
    expect(stepTo("Home", 2, 3)).toBe(0);
    expect(stepTo("End", 0, 3)).toBe(2);
  });

  it("leave every other key, and an empty list, alone", () => {
    expect(stepTo("Enter", 1, 3)).toBeNull();
    expect(stepTo("ArrowDown", 0, 0)).toBeNull();
  });
});
