import { readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { LOGO_PATH } from "./Logo";

const WEB = process.cwd();   // vitest runs from the web folder
const INDEX = readFileSync(join(WEB, "index.html"), "utf8");
const FAVICON_FILE = join(WEB, "src", "favicon.svg");
const FAVICON = readFileSync(FAVICON_FILE, "utf8");
const TITLE = "Agentic Trade-finance Examination Workbench";

describe("index.html", () => {
  it("has exactly one title, the product name, and no trace of the old title", () => {
    expect(INDEX.match(/<title>/g)).toHaveLength(1);
    expect(INDEX).toContain(`<title>${TITLE}</title>`);
    expect(INDEX).not.toContain("CS22 trade-finance workbench");
  });

  it("links the SVG favicon from src/ (Vite hashes it into assets) with one icon link", () => {
    const links = INDEX.match(/<link\b[^>]*>/g) ?? [];
    const icons = links.filter((l) => /\brel="icon"/.test(l));
    expect(icons).toHaveLength(1);
    expect(icons[0]).toContain('type="image/svg+xml"');
    expect(icons[0]).toContain('href="/src/favicon.svg"');
  });

  it("carries no inline style, style attribute or event handler attribute", () => {
    expect(INDEX).not.toMatch(/<style/);
    expect(INDEX).not.toMatch(/\sstyle=/);
    expect(INDEX).not.toMatch(/\son[a-z]+=/);
  });
});

describe("favicon.svg", () => {
  it("draws the same O1 path as the app bar logo (drift guard) on the light-blue tile", () => {
    const paths = FAVICON.match(/<path\b[^>]*>/g) ?? [];
    expect(paths).toHaveLength(1);
    expect(paths[0]).toContain(`d="${LOGO_PATH}"`);
    expect(paths[0]).toContain('fill-rule="evenodd"');
    expect(FAVICON).toContain('fill="#0f6cbd"');
  });

  it("is a small static file with no script, style, link or external URL", () => {
    expect(statSync(FAVICON_FILE).size).toBeLessThan(2048);
    expect(FAVICON).not.toMatch(/<script|<style|href|xlink/i);
    const urls = FAVICON.match(/https?:\/\/[^"'\s)]+/g) ?? [];
    expect(urls).toEqual(["http://www.w3.org/2000/svg"]);
  });
});
