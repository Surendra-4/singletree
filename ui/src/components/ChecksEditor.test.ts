import { describe, expect, it } from "vitest";
import { checksLimit } from "./ChecksEditor";

describe("the limit on completion checks", () => {
  it("lets checks be added below the server's limit and says why not from there on", () => {
    expect(checksLimit(0, 8)).toBeNull();
    expect(checksLimit(7, 8)).toBeNull();
    expect(checksLimit(8, 8)).toBe("A message can bring at most 8 completion checks.");
    // More than that can be there already, kept from before the limit was lowered.
    expect(checksLimit(9, 8)).toBe("A message can bring at most 8 completion checks.");
    expect(checksLimit(1, 1)).toBe("A message can bring at most 1 completion check.");
  });

  it("does not exist for a server that names none", () => {
    expect(checksLimit(500, undefined)).toBeNull();
  });
});
