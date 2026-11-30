import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

const SRC = join(process.cwd(), "src");   // vitest runs from the web folder

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? (name === "__fixtures__" ? [] : files(full)) : [full];
  });
}

const production = files(SRC).filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\.tsx?$/.test(f) && !f.endsWith("test-utils.tsx") && !f.endsWith("test-setup.ts"));

describe("containment of untrusted content", () => {
  it("has production sources to check", () => {
    expect(production.length).toBeGreaterThan(15);
  });

  it("never renders raw HTML, evaluates text or writes the document", () => {
    const banned = [/dangerouslySetInnerHTML/, /\.innerHTML\b/, /\.outerHTML\b/, /insertAdjacentHTML/, /document\.write/, /\beval\s*\(/, /new Function\s*\(/, /\bsetTimeout\s*\(\s*["'`]/, /createContextualFragment/, /DOMParser/];
    for (const file of production) {
      const text = readFileSync(file, "utf8");
      for (const pattern of banned) expect(text, `${file} matches ${pattern}`).not.toMatch(pattern);
    }
  });

  it("uses no inline style attribute (the CSP forbids inline styles) and no inline event handler string", () => {
    for (const file of production) {
      const text = readFileSync(file, "utf8");
      expect(text, file).not.toMatch(/style=\{\{/);
      expect(text, file).not.toMatch(/\son[A-Z][a-zA-Z]+="/);
    }
  });

  it("has no timer or interval, so the workbench never polls the serverless database", () => {
    for (const file of production) {
      const text = readFileSync(file, "utf8");
      expect(text, file).not.toMatch(/\bsetInterval\s*\(/);
      expect(text, file).not.toMatch(/\bsetTimeout\s*\(/);
    }
  });

  it("holds no secret, no token literal and does not store tokens itself", () => {
    for (const file of production) {
      const text = readFileSync(file, "utf8");
      expect(text, file).not.toMatch(/localStorage|sessionStorage\.(set|get)Item|document\.cookie/);
      expect(text, file).not.toMatch(/client_secret|password\s*[:=]|-----BEGIN/i);
    }
  });

  it("the resource-owner password flow does not exist here", () => {
    for (const file of production) expect(readFileSync(file, "utf8"), file).not.toMatch(/acquireTokenByUsernamePassword|grant_type\s*[:=]\s*["']password/);
  });
});
