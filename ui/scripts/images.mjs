// Draws the PNGs in public/ from the mark in public/favicon.svg, with Playwright's Chromium:
//
//   node scripts/images.mjs
//
// They are committed, so this is run again only when the mark or the name changes.

import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const file = (name) => fileURLToPath(new URL(`../public/${name}`, import.meta.url));
const mark = await readFile(file("favicon.svg"), "utf8");
const font = (await readFile(file("fonts/host-grotesk.woff2"))).toString("base64");

// The colours of tokens.css in the light theme. An icon has a ground of its own, because the dark
// mark alone cannot be seen on a dark tab or home screen.
const icon = (radius, inset) => `
  body { background: transparent }
  .tile { display: grid; place-items: center; height: 100vh; border-radius: ${radius}; background: #fff }
  svg { width: ${inset} }`;

// The mark at scale, as on the new-session screen: its ring on a line that crosses the picture.
const PREVIEW = `
  body { background: #fff; color: #0f1013 }
  .line { position: absolute; top: 236px; left: 0; width: 100%; height: 2px; background: #d4d4ce }
  .ring { position: absolute; top: 193px; left: 120px; width: 88px; height: 88px;
          border: 8px solid; border-radius: 50%; background: #fff }
  h1 { position: absolute; top: 322px; left: 114px; margin: 0; font: 600 108px/1 "Host Grotesk";
       letter-spacing: -0.03em }
  p { position: absolute; top: 452px; left: 120px; margin: 0; color: #464850;
      font: 400 35px/1.3 "Host Grotesk" }`;

const pictures = [
  {
    name: "favicon.png",
    size: [32, 32],
    style: icon("7px", "100%"),
    body: `<div class="tile">${mark}</div>`,
  },
  {
    // The system rounds the corners itself.
    name: "apple-touch-icon.png",
    size: [180, 180],
    style: icon("0", "76%"),
    body: `<div class="tile">${mark}</div>`,
  },
  {
    name: "og.png",
    size: [1200, 630],
    style: PREVIEW,
    body: `<div class="line"></div><div class="ring"></div><h1>Singletree</h1>
           <p>A self-hosted agent harness for small open models</p>`,
  },
];

const browser = await chromium.launch();
try {
  for (const { name, size, style, body } of pictures) {
    const [width, height] = size;
    const page = await browser.newPage({ viewport: { width, height }, colorScheme: "light" });
    await page.setContent(`<style>
      @font-face { font-family: "Host Grotesk"; font-weight: 300 800;
                   src: url(data:font/woff2;base64,${font}) }
      * { box-sizing: border-box }
      body { margin: 0; -webkit-font-smoothing: antialiased }
      ${style}</style>${body}`);
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: file(name), omitBackground: true });
    await page.close();
  }
} finally {
  await browser.close();
}
