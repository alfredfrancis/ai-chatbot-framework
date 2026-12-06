// Checks the design rules in AGENTS.md (rule 7) and PRODUCT.md that tokens and CSS can break without a test
// failing: `npm run check:design` (part of `make check`). Exits 1 and lists every problem.
//   1. Contrast: each colour pair the brand book uses meets WCAG 2.2 AA in every theme (4.5:1 text, 3:1 UI).
//   2. Scales: every light value has a dark one; spacing on a 4px grid; controls ≥ 40px (control-sm is the
//      one 32px exception, for dense rows); type sizes ≥ 13px.
//   3. Components: no raw colours outside tokens.css; no font-size under the 13px caption floor.
// `--self-test` feeds it known-bad input and fails unless every check fires.
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const SRC = fileURLToPath(new URL("../src/", import.meta.url));

// [foreground, background, minimum ratio, why]. Text pairs need 4.5:1, UI parts (outlines, focus ring) 3:1.
const SURFACES = ["bg", "bg-raised", "bg-elevated", "bg-hover"];
export const PAIRS = [
  ...[...SURFACES, "bg-selected"].map((s) => ["text", s, 4.5, "primary text"]),
  ...[...SURFACES, "bg-selected"].map((s) => ["text-muted", s, 4.5, "secondary text"]),
  ...SURFACES.map((s) => ["text-faint", s, 4.5, "timestamps, counts (not on bg-selected)"]),
  ...SURFACES.slice(0, 3).map((s) => ["accent-text", s, 4.5, "links"]),
  ...SURFACES.slice(0, 3).map((s) => ["danger", s, 4.5, "error text"]),
  ...SURFACES.slice(0, 3).map((s) => ["warning", s, 4.5, "needs-attention text"]),
  ["accent-fg", "accent", 4.5, "primary button label"],
  ["accent-text", "accent-subtle", 4.5, "success badge"],
  ["danger", "danger-subtle", 4.5, "error banner"],
  ["warning", "warning-subtle", 4.5, "warning badge"],
  ["accent-2", "accent-2-subtle", 4.5, "category tag"],
  ["border-strong", "bg-elevated", 3, "input outline"],
  ...SURFACES.slice(0, 3).map((s) => ["accent", s, 3, "focus ring"]),
];

const hex = (v) => {
  const m = /^#([0-9a-f]{6})$/i.exec(v.trim());
  if (!m) return null;
  return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255);
};
const lum = (rgb) => {
  const [r, g, b] = rgb.map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
export const contrast = (a, b) => {
  const [x, y] = [lum(hex(a)), lum(hex(b))].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};
const px = (v) => (/^\d+(\.\d+)?px$/.test(v) ? parseFloat(v) : null);

export function checkTokens(tokens) {
  const problems = [];
  const themes = tokens.color.themes.map((t) => t.id);
  const byName = Object.fromEntries(tokens.color.tokens.map((t) => [t.name, t]));
  const val = (t, theme) => (typeof t.value === "string" ? t.value : t.value[theme]);
  for (const t of tokens.color.tokens) {
    for (const theme of themes) if (typeof t.value !== "string" && !t.value[theme]) problems.push(`color ${t.name}: no ${theme} value`);
  }
  for (const [fg, bg, min, why] of PAIRS) {
    if (!byName[fg] || !byName[bg]) { problems.push(`contrast: unknown token in pair ${fg} on ${bg}`); continue; }
    for (const theme of themes) {
      const a = val(byName[fg], theme), b = val(byName[bg], theme);
      if (!a || !b || !hex(a) || !hex(b)) continue;
      const r = contrast(a, b);
      if (r < min) problems.push(`contrast ${theme}: ${fg} ${a} on ${bg} ${b} is ${r.toFixed(2)}:1, needs ${min}:1 (${why})`);
    }
  }
  for (const t of tokens.spacing.tokens) {
    const n = px(t.value);
    if (n === null || n % 4 !== 0) problems.push(`spacing ${t.name}: ${t.value} is off the 4px grid`);
  }
  for (const t of tokens.size.tokens.filter((s) => s.name.startsWith("control-") && s.name !== "control-sm")) {
    if ((px(t.value) ?? 0) < 40) problems.push(`size ${t.name}: ${t.value} is under the 40px control minimum`);
  }
  for (const s of tokens.type.groups.flatMap((g) => g.styles)) {
    if ((px(s.fontSize) ?? 0) < 13) problems.push(`type ${s.name}: ${s.fontSize} is under the 13px floor`);
  }
  return problems;
}

const COLOUR = /#[0-9a-f]{3,8}\b|\b(?:rgba?|hsla?|oklch|lab|lch)\(/i;
export function checkSource(name, text) {
  const problems = [];
  text.split("\n").forEach((line, i) => {
    const code = line.replace(/\/\*.*?\*\/|\/\/.*$/g, "");
    if (COLOUR.test(code)) problems.push(`${name}:${i + 1}: raw colour; use a token (var(--…)) from design/tokens.json`);
    for (const m of code.matchAll(/font-?[sS]ize:\s*["']?(\d+(?:\.\d+)?)px/g)) {
      if (parseFloat(m[1]) < 13) problems.push(`${name}:${i + 1}: font-size ${m[1]}px is under the 13px caption floor`);
    }
  });
  return problems;
}

function walk(dir) {
  return readdirSync(dir).flatMap((f) => {
    const p = join(dir, f);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

function selfTest() {
  const good = JSON.parse(readFileSync(new URL("../../design/tokens.json", import.meta.url), "utf8"));
  const bad = structuredClone(good);
  const set = (name, theme, v) => { bad.color.tokens.find((t) => t.name === name).value[theme] = v; };
  set("text-muted", "light", "#b0b0b0"); // too light on white
  delete bad.color.tokens.find((t) => t.name === "danger").value.dark;
  bad.spacing.tokens[0].value = "5px";
  bad.size.tokens.find((t) => t.name === "control-md").value = "36px";
  bad.type.groups[1].styles.at(-1).fontSize = "12px";
  const tok = checkTokens(bad);
  const src = checkSource("x.css", ".a { color: #fff; font-size: 11px }\n.b { background: rgba(0,0,0,.5) }\n.c { color: var(--text); font-size: 13px }");
  const want = [/contrast light: text-muted/, /danger: no dark value/, /spacing space-1/, /control-md/, /type caption/];
  const missing = want.filter((re) => !tok.some((p) => re.test(p)));
  console.log(`self-test: ${tok.length} token problems, ${src.length} source problems found in known-bad input`);
  if (missing.length || src.length !== 3) { console.error("self-test FAILED: missed", missing, src); process.exit(1); }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  if (process.argv.includes("--self-test")) { selfTest(); process.exit(0); }
  const tokens = JSON.parse(readFileSync(new URL("../../design/tokens.json", import.meta.url), "utf8"));
  const files = walk(SRC).filter((f) => /\.(css|tsx?)$/.test(f) && !f.endsWith("tokens.css"));
  const problems = [...checkTokens(tokens), ...files.flatMap((f) => checkSource(f.slice(SRC.length - 4), readFileSync(f, "utf8")))];
  for (const p of problems) console.error(p);
  console.log(`check-design: ${PAIRS.length} colour pairs × ${tokens.color.themes.length} themes, ${files.length} source files: ${problems.length ? `${problems.length} problem(s)` : "ok"}`);
  process.exit(problems.length ? 1 : 0);
}
