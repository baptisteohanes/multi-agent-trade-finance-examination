import { render } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { GLYPHS, ICON_NAMES, Icon, type IconName } from "./icons";

const SRC = join(process.cwd(), "src");
const REGULAR_ONLY: IconName[] = ["navigation", "panel_left_contract", "panel_left_expand"];

describe("vendored Fluent System Icons", () => {
  it("has 22 glyphs, every one with a regular path, and a filled path for the 19 that need one", () => {
    expect(ICON_NAMES).toHaveLength(22);
    expect(Object.keys(GLYPHS).sort()).toEqual([...ICON_NAMES].sort());
    for (const name of ICON_NAMES) {
      const g = GLYPHS[name];
      expect(g.regular.length, name).toBeGreaterThan(20);
      if (REGULAR_ONLY.includes(name)) expect(g.filled, name).toBeUndefined();
      else expect(g.filled?.length, name).toBeGreaterThan(20);
    }
    expect(ICON_NAMES.filter((n) => GLYPHS[n].filled)).toHaveLength(19);
  });

  it("renders a decorative 20 px svg with one path, currentColor and no title", () => {
    for (const name of ICON_NAMES) {
      const { container, unmount } = render(<Icon name={name} />);
      const svg = container.querySelector("svg");
      expect(svg?.getAttribute("viewBox"), name).toBe("0 0 20 20");
      expect(svg?.getAttribute("fill"), name).toBe("currentColor");
      expect(svg?.getAttribute("aria-hidden"), name).toBe("true");
      expect(svg?.getAttribute("focusable"), name).toBe("false");
      expect(svg?.querySelectorAll("path"), name).toHaveLength(1);
      expect(svg?.querySelector("title"), name).toBeNull();
      expect(svg?.getAttribute("title"), name).toBeNull();
      expect(svg?.hasAttribute("style"), name).toBe(false);
      expect(container.textContent, name).toBe("");
      unmount();
    }
  });

  it("draws the filled variant differently from the regular one", () => {
    for (const name of ICON_NAMES.filter((n) => !REGULAR_ONLY.includes(n))) {
      const regular = render(<Icon name={name} />);
      const filled = render(<Icon name={name} filled />);
      expect(regular.container.querySelector("path")?.getAttribute("d"), name).not.toBe(filled.container.querySelector("path")?.getAttribute("d"));
      regular.unmount();
      filled.unmount();
    }
  });

  it("falls back to the regular glyph where there is no filled one", () => {
    const a = render(<Icon name="navigation" />);
    const b = render(<Icon name="navigation" filled />);
    expect(a.container.querySelector("path")?.getAttribute("d")).toBe(b.container.querySelector("path")?.getAttribute("d"));
  });

  it("names its source package and version and keeps the licence beside the module", () => {
    const source = readFileSync(join(SRC, "icons.tsx"), "utf8");
    expect(source).toContain("@fluentui/svg-icons 1.1.347");
    expect(source).toContain("LICENSE-fluentui-system-icons.txt");
    const licence = readFileSync(join(SRC, "LICENSE-fluentui-system-icons.txt"), "utf8");
    expect(licence).toContain("MIT License");
    expect(licence).toContain("Copyright (c) 2020 Microsoft Corporation");
  });
});
