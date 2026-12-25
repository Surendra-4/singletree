import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  loadChecks,
  loadConnection,
  loadRailOpen,
  loadSingleKeys,
  saveChecks,
  saveConnection,
  saveRailOpen,
  saveSingleKeys,
  takeSettingsNotice,
} from "./settings";

/** The part of localStorage the settings use, over a Map. */
function fakeStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
  };
}

describe("stored settings", () => {
  let warn: ReturnType<typeof vi.spyOn>;
  beforeEach(() => {
    warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    warn.mockRestore();
    takeSettingsNotice();
  });

  it("gives back what was saved", () => {
    vi.stubGlobal("localStorage", fakeStorage());
    saveConnection({ baseUrl: "http://srv", apiKey: "k" });
    saveChecks("ses_1", [{ name: "tests", command: "pytest -q" }]);
    expect(loadConnection()).toEqual({ baseUrl: "http://srv", apiKey: "k" });
    expect(loadChecks("ses_1")).toEqual([{ name: "tests", command: "pytest -q" }]);
    expect(loadChecks("ses_2")).toEqual([]);
    expect(takeSettingsNotice()).toBeNull();
  });

  it("shows the rail and keeps the one-character shortcuts on until told otherwise", () => {
    vi.stubGlobal("localStorage", fakeStorage());
    expect(loadRailOpen()).toBe(true);
    expect(loadSingleKeys()).toBe(true);
    saveRailOpen(false);
    saveSingleKeys(false);
    expect(loadRailOpen()).toBe(false);
    expect(loadSingleKeys()).toBe(false);
  });

  it("forgets a session's checks when they are saved empty", () => {
    const storage = fakeStorage();
    vi.stubGlobal("localStorage", storage);
    saveChecks("ses_1", [{ name: "a", command: "b" }]);
    saveChecks("ses_1", []);
    expect(storage.data.get("singletree.checks")).toBe("{}");
  });

  it("resets a value that is not JSON and says so once", () => {
    const storage = fakeStorage({ "singletree.connection": "{not json" });
    vi.stubGlobal("localStorage", storage);
    expect(loadConnection()).toEqual({ baseUrl: "", apiKey: "" });
    expect(storage.data.has("singletree.connection")).toBe(false);
    expect(warn).toHaveBeenCalledOnce();
    expect(takeSettingsNotice()).toMatch(/could not be read and were reset/);
    expect(takeSettingsNotice()).toBeNull();
  });

  it("resets a value of the wrong shape instead of trusting it", () => {
    const storage = fakeStorage({
      "singletree.connection": '{"baseUrl":5}',
      "singletree.checks": '{"ses_1":[{"name":"x"}]}',
    });
    vi.stubGlobal("localStorage", storage);
    expect(loadConnection()).toEqual({ baseUrl: "", apiKey: "" });
    expect(loadChecks("ses_1")).toEqual([]);
    expect(storage.data.size).toBe(0);
    expect(takeSettingsNotice()).not.toBeNull();
  });

  it("uses the defaults quietly when the browser blocks storage", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => {
        throw new DOMException("denied", "SecurityError");
      },
    });
    expect(loadConnection()).toEqual({ baseUrl: "", apiKey: "" });
    expect(warn).not.toHaveBeenCalled();
    expect(takeSettingsNotice()).toBeNull();
  });
});
