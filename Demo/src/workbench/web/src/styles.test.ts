import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

const DIR = join(process.cwd(), "src", "styles");   // vitest runs from the web folder
const FILES = readdirSync(DIR).filter((f) => f.endsWith(".css")).sort();
const css = (name: string): string => readFileSync(join(DIR, name), "utf8");
const ALL = FILES.map((f) => ({ name: f, text: css(f) }));
const TOKENS = css("tokens.css");
const SHELL = css("shell.css");

/** The text between the braces that follow `header` (balanced), or null. */
function block(text: string, header: string, from = 0): { body: string; end: number } | null {
  const start = text.indexOf(header, from);
  if (start < 0) return null;
  const open = text.indexOf("{", start + header.length - 1);
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === "{") depth++;
    if (text[i] === "}" && --depth === 0) return { body: text.slice(open + 1, i), end: i };
  }
  return null;
}

/** Normalised declarations of a rule body: trimmed, sorted, no empties. */
function declarations(body: string): string[] {
  return body.split(";").map((d) => d.replace(/\s+/g, " ").trim()).filter(Boolean).sort();
}

/** Every rule of a block body in order, nested at-rules (such as @supports) flattened: [{ selector, declarations }]. */
function rules(body: string): { selector: string; declarations: string[] }[] {
  const out: { selector: string; declarations: string[] }[] = [];
  let i = 0;
  while (i < body.length) {
    const open = body.indexOf("{", i);
    if (open < 0) break;
    const header = body.slice(i, open).replace(/\/\*[\s\S]*?\*\//g, "").trim();
    let depth = 0;
    let close = open;
    for (; close < body.length; close++) {
      if (body[close] === "{") depth++;
      if (body[close] === "}" && --depth === 0) break;
    }
    const inner = body.slice(open + 1, close);
    if (header.startsWith("@")) out.push(...rules(inner));
    else out.push({ selector: header, declarations: declarations(inner) });
    i = close + 1;
  }
  return out;
}

function tokens(body: string): Record<string, string> {
  const map: Record<string, string> = {};
  for (const m of body.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) map[m[1] as string] = (m[2] as string).trim();
  return map;
}

const LIGHT = tokens(block(TOKENS, ":root {")?.body ?? "");
const DARK_MEDIA_BLOCK = block(block(TOKENS, "@media (prefers-color-scheme: dark)")?.body ?? "", ':root:not([data-theme="light"])')?.body ?? "";
const DARK_ATTRIBUTE_BLOCK = block(TOKENS, ':root[data-theme="dark"]')?.body ?? "";
const DARK = tokens(DARK_ATTRIBUTE_BLOCK);

function luminance(hex: string): number {
  const h = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

describe("stylesheets: containment (the CSP and the built-CSS test)", () => {
  it("has the six layered files", () => {
    expect(FILES).toEqual(["base.css", "components.css", "pages.css", "responsive.css", "shell.css", "tokens.css"]);
  });

  it("uses no url(), @import, http:// or https:// anywhere", () => {
    for (const { name, text } of ALL) {
      expect(text, name).not.toMatch(/url\(/);
      expect(text, name).not.toMatch(/@import/);
      expect(text, name).not.toMatch(/https?:\/\//);
    }
  });

  it("relies on no :has() and no CSS nesting (older browsers)", () => {
    for (const { name, text } of ALL) expect(text, name).not.toMatch(/:has\(/);
  });

  it("hard-codes no colour outside tokens.css", () => {
    for (const { name, text } of ALL.filter((f) => f.name !== "tokens.css")) {
      const noComments = text.replace(/\/\*[\s\S]*?\*\//g, "");
      expect(noComments, name).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
      expect(noComments, name).not.toMatch(/\b(rgb|rgba|hsl|hsla)\(/);
    }
  });
});

describe("tokens: light, dark and the theme override", () => {
  it("has two identical dark blocks (OS preference and data-theme=dark)", () => {
    expect(DARK_MEDIA_BLOCK.length).toBeGreaterThan(100);
    expect(DARK_ATTRIBUTE_BLOCK.length).toBeGreaterThan(100);
    expect(declarations(DARK_MEDIA_BLOCK)).toEqual(declarations(DARK_ATTRIBUTE_BLOCK));
  });

  it("follows the OS unless data-theme=light is set, and sets color-scheme", () => {
    expect(TOKENS).toContain('@media (prefers-color-scheme: dark)');
    expect(TOKENS).toContain(':root:not([data-theme="light"])');
    expect(block(TOKENS, ":root {")?.body).toContain("color-scheme: light");
    expect(DARK_ATTRIBUTE_BLOCK).toContain("color-scheme: dark");
  });

  const REQUIRED = [
    "--logo-bg", "--brand", "--brand-hover", "--brand-pressed", "--on-brand", "--brand-fg", "--brand-tint", "--brand-tint-border",
    "--fg1", "--fg2", "--fg3", "--fg-disabled", "--bg1", "--bg2", "--bg3", "--bg4", "--bg-canvas", "--bg-disabled", "--stroke1", "--stroke2", "--stroke3", "--stroke-accessible",
    "--ok-bg", "--ok-fg", "--ok-border", "--warn-bg", "--warn-fg", "--warn-border", "--bad-bg", "--bad-fg", "--bad-border", "--info-bg", "--info-fg", "--info-border",
    "--note-bg", "--note-fg", "--note-border", "--overdue-bg", "--overlay-box", "--overlay-box-stroke", "--shadow2", "--shadow4", "--shadow8", "--focus",
  ];
  it("defines every required token in both themes", () => {
    for (const t of REQUIRED) {
      expect(LIGHT[t], `light ${t}`).toBeTruthy();
      expect(DARK[t], `dark ${t}`).toBeTruthy();
    }
    for (const t of ["--appbar-h", "--sidebar-w", "--rail-w", "--font", "--t-body"]) expect(LIGHT[t], t).toBeTruthy();
  });

  it("uses the agreed logo tile colours", () => {
    expect(LIGHT["--logo-bg"]).toBe("#0f6cbd");
    expect(DARK["--logo-bg"]).toBe("#2886de");
  });

  // [foreground, background, minimum ratio]: 4.5 for text, 3 for non-text (icons, borders, the logo tile)
  const PAIRS: [string, string, number][] = [
    ["--fg1", "--bg1", 4.5], ["--fg2", "--bg1", 4.5], ["--fg3", "--bg1", 4.5], ["--fg1", "--bg-canvas", 4.5], ["--fg3", "--bg-canvas", 4.5], ["--fg2", "--bg3", 4.5], ["--fg1", "--bg3", 4.5], ["--fg1", "--bg2", 4.5],
    ["--brand-fg", "--bg1", 4.5], ["--brand-fg", "--bg-canvas", 4.5], ["--brand-fg", "--brand-tint", 4.5], ["--fg1", "--brand-tint", 4.5], ["--fg2", "--brand-tint", 4.5],
    ["--on-brand", "--brand", 4.5], ["--on-brand", "--brand-hover", 4.5], ["--on-brand", "--brand-pressed", 4.5],
    ["--ok-fg", "--ok-bg", 4.5], ["--warn-fg", "--warn-bg", 4.5], ["--bad-fg", "--bad-bg", 4.5], ["--info-fg", "--info-bg", 4.5], ["--note-fg", "--note-bg", 4.5],
    ["--ok-fg", "--bg1", 4.5], ["--bad-fg", "--bg1", 4.5], ["--bad-fg", "--bg-canvas", 4.5], ["--ok-fg", "--bg-canvas", 4.5], ["--fg1", "--overdue-bg", 4.5],
    ["--stroke-accessible", "--bg1", 3], ["--focus", "--bg1", 3], ["--focus", "--bg-canvas", 3], ["--fg2", "--bg1", 3],
    ["--on-brand", "--logo-bg", 3], ["--logo-bg", "--bg1", 3],
  ];
  it.each([["light", LIGHT], ["dark", DARK]] as const)("meets the contrast minimums for every listed pair (%s)", (_name, map) => {
    for (const [fg, bg, min] of PAIRS) {
      const ratio = contrast(map[fg] as string, map[bg] as string);
      expect(ratio, `${_name} ${fg} on ${bg} = ${ratio.toFixed(2)}`).toBeGreaterThanOrEqual(min);
    }
  });
});

describe("shell: the sidebar rail", () => {
  const A = block(SHELL, "@media (min-width: 900px) {")?.body ?? "";
  const B = block(SHELL, "@media (min-width: 900px) and (max-width: 1199px) {")?.body ?? "";

  it("has the user-collapsed rail block and the forced rail block with identical declarations", () => {
    const a = rules(A);
    const b = rules(B);
    expect(a.length).toBeGreaterThan(5);
    expect(a.map((r) => r.declarations)).toEqual(b.map((r) => r.declarations));
    expect(a.every((r) => r.selector.includes(".shell.rail"))).toBe(true);
  });

  it("never hides a label with display: none or visibility: hidden (the names must stay in the accessibility tree)", () => {
    for (const r of rules(SHELL).filter((x) => /nav-label|nav-group-label/.test(x.selector))) {
      for (const d of r.declarations) {
        expect(d, r.selector).not.toMatch(/^display: none/);
        expect(d, r.selector).not.toMatch(/^visibility: hidden/);
      }
    }
  });

  it("places the tooltip with anchor positioning inside @supports only", () => {
    expect(SHELL).toContain("@supports (anchor-name: --nav)");
    expect(SHELL).toContain("position-anchor: --nav");
    for (const { name, text } of ALL.filter((f) => f.name !== "shell.css")) expect(text, name).not.toContain("position-anchor");
  });

  it("keeps the sidebar above sticky table headers and below the app bar", () => {
    expect(SHELL).toMatch(/\.sidebar \{[^}]*z-index: 5;/);
    expect(css("components.css")).toMatch(/thead th \{[^}]*z-index: 1;/);
    expect(SHELL).toMatch(/\.appbar \{[^}]*z-index: 10;/);
  });
});

/** Start and end offsets of every block whose header is `header` (balanced braces). */
function spans(text: string, header: string): { start: number; end: number; body: string }[] {
  const out: { start: number; end: number; body: string }[] = [];
  let from = 0;
  for (;;) {
    const b = block(text, header, from);
    if (!b) return out;
    const start = b.end - b.body.length - 1;
    out.push({ start, end: b.end, body: b.body });
    from = b.end;
  }
}

describe("push sidebar (below 900 px)", () => {
  const RESPONSIVE = css("responsive.css");
  const strip = (s: string): string => s.replace(/\/\*[\s\S]*?\*\//g, "");

  it("has block C (below 600px) with the same rail declarations as block A, every selector under .shell.nav-open", () => {
    const A = block(SHELL, "@media (min-width: 900px) {")?.body ?? "";
    const C = block(SHELL, "@media (max-width: 599px) {")?.body ?? "";
    const a = rules(A);
    const c = rules(C);
    expect(c.length).toBeGreaterThan(5);
    expect(c.map((r) => r.declarations)).toEqual(a.map((r) => r.declarations));
    expect(c.every((r) => r.selector.includes(".shell.nav-open"))).toBe(true);
    expect(c[0]?.selector).toBe(".shell.nav-open");
    expect(c[0]?.declarations).toEqual(["--nav-w: var(--rail-w)"]);
  });

  it("has no scrim anywhere and no overlay, transform or shadow on the sidebar", () => {
    for (const { name, text } of ALL) expect(strip(text), name).not.toMatch(/scrim/);
    for (const { name, text } of ALL) expect(strip(text), name).not.toContain("drawer-open");
    const narrow = block(RESPONSIVE, "@media (max-width: 899px) {")?.body ?? "";
    for (const r of rules(narrow).filter((x) => /\.sidebar/.test(x.selector))) {
      for (const d of r.declarations) {
        expect(d, r.selector).not.toMatch(/^position: fixed/);
        expect(d, r.selector).not.toMatch(/^transform/);
        expect(d, r.selector).not.toMatch(/^box-shadow/);
        expect(d, r.selector).not.toMatch(/^display: none/);
      }
    }
    expect(strip(RESPONSIVE)).not.toMatch(/\.sidebar[^{]*\{[^}]*(position: fixed|transform|box-shadow)/);
  });

  it("hides the closed sidebar with visibility: hidden in a 0px column and shows it under .shell.nav-open", () => {
    const narrow = block(RESPONSIVE, "@media (max-width: 899px) {")?.body ?? "";
    const rs = rules(narrow);
    expect(rs.find((r) => r.selector === ".sidebar")?.declarations).toContain("visibility: hidden");
    expect(rs.find((r) => r.selector === ".shell")?.declarations).toContain("--nav-w: 0px");
    expect(rs.find((r) => r.selector === ".shell.nav-open .sidebar")?.declarations).toContain("visibility: visible");
    const wide = block(RESPONSIVE, "@media (min-width: 600px) and (max-width: 899px) {")?.body ?? "";
    expect(rules(wide).find((r) => r.selector === ".shell.nav-open")?.declarations).toEqual(["--nav-w: var(--sidebar-w)"]);
  });

  it("puts every transition inside prefers-reduced-motion: no-preference (the global reduce rule of base.css stays)", () => {
    for (const { name, text } of ALL) {
      const clean = strip(text);
      const allowed = spans(clean, "@media (prefers-reduced-motion: no-preference)");
      const reduce = spans(clean, "@media (prefers-reduced-motion: reduce)");
      for (const m of clean.matchAll(/\btransition(-[a-z]+)?\s*:/g)) {
        const at = m.index as number;
        const inNo = allowed.some((s) => at > s.start && at < s.end);
        const inReduce = reduce.some((s) => at > s.start && at < s.end);
        expect(inNo || inReduce, `${name}: ${clean.slice(at, at + 60)}`).toBe(true);
      }
    }
    expect(strip(css("base.css"))).toMatch(/prefers-reduced-motion: reduce[\s\S]*transition: none !important/);
    expect(strip(RESPONSIVE)).toContain("@media (prefers-reduced-motion: no-preference)");
  });

  it("keys the card lists on the width of .content with a container query", () => {
    expect(SHELL).toMatch(/\.content \{[^}]*container-type: inline-size;/);
    const c = strip(RESPONSIVE);
    const inContainer = spans(c, "@container (max-width: 719px)");
    expect(inContainer).toHaveLength(1);
    const body = inContainer[0]?.body ?? "";
    expect(body).toContain("table, tbody, tr, td, th { display: block; }");
    expect(body).toContain("td::before { content: attr(data-label);");
    // the table rules are not left in a media query
    for (const m of spans(c, "@media (max-width: 719px)")) expect(m.body).not.toMatch(/table, tbody, tr, td, th/);
    expect(c).not.toMatch(/@container [a-z]/);
  });
});

describe("user identity text (UPN) below 720 px (user-approved exception D38)", () => {
  it("is visually hidden only inside the 719px media block, with the clip pattern, never display: none or visibility: hidden", () => {
    for (const { name, text } of ALL.filter((f) => f.name !== "responsive.css")) expect(text, name).not.toContain(".upn");
    const text = css("responsive.css").replace(/\/\*[\s\S]*?\*\//g, "");
    const media = block(text, "@media (max-width: 719px)");
    expect(media).not.toBeNull();
    const inMedia = rules(media?.body ?? "").filter((r) => r.selector.includes(".who .upn"));
    expect(inMedia).toHaveLength(1);
    const decls = inMedia[0]?.declarations.join(";") ?? "";
    expect(decls).toContain("clip-path: inset(50%)");
    expect(decls).toContain("position: absolute");
    expect(decls).toContain("overflow: hidden");
    // the one rule that names .upn is the one inside the 719px block: the 720px-and-wider layout never hides it
    expect(text.match(/\.who \.upn/g)).toHaveLength(1);
    expect(text).not.toMatch(/\.upn[^{]*\{[^}]*(display: none|visibility: hidden)/);
  });
});
