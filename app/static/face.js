// Suno's face: a 16 by 16 pixel character on a scalloped shape. It blinks, talks on a call and sleeps when paused.
// b headphones, a body, l light, s shade, e eye
"use strict";

const PIXELS = [
  "......bbbb......",
  "....bb....bb....",
  "...b........b...",
  "..b..aaaaaa..b..",
  "..b.allaaaaa.b..",
  ".bbalaaaaaaaabb.",
  ".bbaaaaaaaaaabb.",
  ".bbaaeaaaaeaabb.",
  ".bbaaeaaaaeaabb.",
  "..aaaaaaaaaaaa..",
  "..aaaaaaaaaaaa..",
  "..saaaaaaaaaas..",
  "...saaaaaaaas...",
  "....ssssssss....",
];
const PAINT = {
  a: "var(--a)",
  b: "var(--b)",
  l: "#fff",
  s: "color-mix(in srgb, var(--a) 62%, var(--b))",
  e: "#2b0713",
};

const block = (x, y, w, h, fill) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${fill}"/>`;

const SCALLOP = (() => {
  let d = "";
  for (let i = 0; i < 180; i++) {
    const a = (i * Math.PI) / 90;
    const r = 22.2 + 1.6 * Math.cos(9 * a);
    d += `${i ? "L" : "M"}${(24 + r * Math.cos(a)).toFixed(2)} ${(24 + r * Math.sin(a)).toFixed(2)}`;
  }
  return d + "Z";
})();

/** `size` is the character's width in pixels; a multiple of 16 keeps its edges sharp. */
function face(size, mood = "") {
  // Slightly wider than one unit, so no hairlines show between blocks.
  const body = PIXELS.map((row, y) =>
    [...row].map((c, x) => (c === "." ? "" : block(x, y, 1.03, 1.03, PAINT[c === "e" ? "a" : c]))).join("")
  ).join("");
  const e = PAINT.e;
  const eyes =
    mood === "asleep"
      ? block(4, 8, 3, 1, e) + block(9, 8, 3, 1, e)
      : block(5, 8, 1, 1, e) + block(10, 8, 1, 1, e) + `<g class="blink">${block(5, 7, 1, 1, e)}${block(10, 7, 1, 1, e)}</g>`;
  const talk =
    mood === "talking"
      ? block(7, 10, 2, 1, e) +
        `<g class="mouth">${block(7, 11, 2, 1, e)}</g>` +
        `<g class="wave">${block(-1, 5, 1, 4, "var(--a)")}${block(16, 5, 1, 4, "var(--a)")}</g>`
      : "";
  const zed = mood === "asleep" ? `<g class="wave">${block(13, 0, 3, 1, "var(--soft)")}${block(14, 1, 1, 1, "var(--soft)")}${block(13, 2, 3, 1, "var(--soft)")}</g>` : "";
  const t = document.createElement("template");
  t.innerHTML =
    `<svg class="face ${mood}" width="${size * 1.5}" height="${size * 1.5}" viewBox="0 0 48 48" aria-hidden="true">` +
    `<path class="scallop" d="${SCALLOP}" fill="var(--tone)"/>` +
    `<svg x="8" y="8" width="32" height="32" viewBox="0 -1 16 16" overflow="visible" shape-rendering="crispEdges">${body}${eyes}${talk}${zed}</svg></svg>`;
  return t.content.firstChild;
}
