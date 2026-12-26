import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { favicon } from "./favicon";

const svgOf = (url: string) => decodeURIComponent(url.replace("data:image/svg+xml,", ""));

describe("the tab's icon", () => {
  it("is an SVG data URL of the mark: a ring on a line", () => {
    const url = favicon("idle");
    expect(url.startsWith("data:image/svg+xml,")).toBe(true);
    const svg = svgOf(url);
    expect(svg).toMatch(/^<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" viewBox="0 0 20 20">/);
    expect(svg).toContain("<circle");
    expect(svg).toContain("<path");
    expect(svg.endsWith("</svg>")).toBe(true);
  });

  it("is ink when idle, blue while the session works and amber while it waits", () => {
    expect(svgOf(favicon("idle"))).toContain("g{color:#0f1013}");
    expect(svgOf(favicon("working"))).toContain("g{color:#0090d0}");
    expect(svgOf(favicon("waiting"))).toContain("g{color:#a85900}");
  });

  it("takes the lighter colour of each state on a dark tab", () => {
    const dark = (url: string) =>
      /prefers-color-scheme:dark\)\{g\{color:(#[0-9a-f]{6})/.exec(svgOf(url))?.[1];
    expect(dark(favicon("idle"))).toBe("#f3f3f0");
    expect(dark(favicon("working"))).toBe("#1fcbff");
    expect(dark(favicon("waiting"))).toBe("#f0b24a");
  });

  it("fills the ring only while the session waits, so the state is a shape too", () => {
    expect(svgOf(favicon("waiting"))).toContain('fill="currentColor"/>');
    expect(svgOf(favicon("idle"))).not.toContain('fill="currentColor"/>');
    expect(svgOf(favicon("working"))).not.toContain('fill="currentColor"/>');
  });

  it("gives each state an icon of its own, and the same one every time", () => {
    const all = [favicon("idle"), favicon("working"), favicon("waiting")];
    expect(new Set(all).size).toBe(3);
    expect(favicon("working")).toBe(all[1]);
  });

  it("is the same mark as the file that shows before the scripts run", () => {
    const file = readFileSync(new URL("../public/favicon.svg", import.meta.url), "utf8");
    expect(file.trim()).toBe(svgOf(favicon("idle")));
  });
});
