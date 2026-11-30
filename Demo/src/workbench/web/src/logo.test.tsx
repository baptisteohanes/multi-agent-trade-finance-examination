import { render } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { LOGO_PATH, Logo } from "./Logo";

describe("the O1 logo", () => {
  it("is a decorative tile holding one svg path, with no text, title or style", () => {
    const { container } = render(<Logo />);
    const wrapper = container.firstElementChild as HTMLElement;
    expect(wrapper.getAttribute("aria-hidden")).toBe("true");
    expect(wrapper.className).toBe("logo");
    const svg = wrapper.querySelector("svg");
    expect(svg?.getAttribute("viewBox")).toBe("0 0 20 20");
    expect(svg?.getAttribute("fill")).toBe("currentColor");
    expect(svg?.getAttribute("fill-rule")).toBe("evenodd");
    expect(svg?.getAttribute("aria-hidden")).toBe("true");
    expect(svg?.getAttribute("focusable")).toBe("false");
    expect(svg?.querySelectorAll("path")).toHaveLength(1);
    expect(svg?.querySelector("path")?.getAttribute("d")).toBe(LOGO_PATH);
    expect(svg?.querySelector("title")).toBeNull();
    expect(svg?.hasAttribute("style")).toBe(false);
    expect(wrapper.hasAttribute("style")).toBe(false);
    expect(container.textContent).toBe("");
  });

  it("is repo-owned: Logo.tsx does not mention a Fluent package", () => {
    const source = readFileSync(join(process.cwd(), "src", "Logo.tsx"), "utf8");
    expect(source).not.toMatch(/fluentui/i);
  });
});
