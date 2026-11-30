import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GLYPHS } from "./icons";
import { Layout, navItems } from "./Layout";
import { LOGO_PATH } from "./Logo";
import { resetThemeForTests } from "./theme";
import { makeMe } from "./test-utils";

const TITLE = "Agentic Trade-finance Examination Workbench";
const CAPS = ["cases", "intake", "sharia", "compliance", "approver", "queue", "console:aml", "notices"];
const ME = makeMe(["Head"], CAPS);

function shell(me: ReturnType<typeof makeMe> | null = ME, onSignOut?: () => void) {
  return render(
    <Layout me={me} upn={me ? "tf.user@demo.test" : null} signaturesAsOf={null} {...(onSignOut ? { onSignOut } : {})}>
      <h1 tabIndex={-1}>Cases</h1>
    </Layout>,
  );
}

let storage: ReturnType<typeof vi.spyOn>[] = [];

beforeEach(() => {
  window.location.hash = "";
  storage = [vi.spyOn(Storage.prototype, "setItem"), vi.spyOn(Storage.prototype, "getItem"), vi.spyOn(Storage.prototype, "removeItem")];
});

afterEach(() => {
  for (const s of storage) s.mockRestore();
  resetThemeForTests();
});

describe("Main navigation", () => {
  it("is one landmark named Main whose links read exactly as their labels, each with one decorative icon", () => {
    shell();
    const nav = screen.getByRole("navigation", { name: "Main" });
    const links = within(nav).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(navItems(CAPS).map((n) => n.label));
    for (const a of links) {
      expect(a.querySelectorAll("svg")).toHaveLength(1);
      expect(a.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
      expect(a.querySelector("svg title")).toBeNull();
      expect(a.hasAttribute("title")).toBe(false);
      expect(a.hasAttribute("aria-label")).toBe(false);
      expect(a.querySelector("span.nav-label")?.textContent).toBe(a.textContent);
    }
  });

  it("groups the links under section labels that are not headings", () => {
    shell();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).queryAllByRole("heading")).toHaveLength(0);
    const lists = within(nav).getAllByRole("list");
    expect(lists.map((l) => l.getAttribute("aria-labelledby"))).toEqual(expect.arrayContaining(["nav-group-cases", "nav-group-approvals", "nav-group-operations", "nav-group-bank-systems", "nav-group-administration"]));
    expect(within(nav).getByText("Approvals").tagName).toBe("P");
  });

  it("marks the current page with aria-current and draws its Filled glyph (idle links draw the Regular one)", () => {
    window.location.hash = "#/gate/PRS-1/G4";
    shell();
    const nav = screen.getByRole("navigation", { name: "Main" });
    const current = within(nav).getByRole("link", { name: "Second approval" });
    const other = within(nav).getByRole("link", { name: "Compliance" });
    expect(current.getAttribute("aria-current")).toBe("page");
    expect(within(nav).getAllByRole("link").filter((a) => a.getAttribute("aria-current") === "page")).toHaveLength(1);
    expect(other.hasAttribute("aria-current")).toBe(false);
    expect(current.querySelector("path")?.getAttribute("d")).toBe(GLYPHS.checkmark_circle.filled);
    expect(other.querySelector("path")?.getAttribute("d")).toBe(GLYPHS.shield_checkmark.regular);
  });

  it("has no sidebar and no breadcrumb when signed out", () => {
    shell(null);
    expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Navigation panel" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Menu" })).toBeNull();
    expect(screen.getByRole("switch", { name: "Dark mode" })).toBeInTheDocument();
  });
});

describe("breadcrumb", () => {
  it("shows the trail, is not a heading, and marks the last crumb as the current page", () => {
    window.location.hash = "#/gate/PRS-1/G4";
    shell();
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Cases", "Case PRS-1", "Gate G4"]);
    expect(within(crumbs).queryAllByRole("heading")).toHaveLength(0);
    expect(crumbs.querySelector('[aria-current="page"]')?.textContent).toBe("Gate G4");
    expect(within(crumbs).getByRole("link", { name: "Case PRS-1" }).getAttribute("href")).toBe("#/cases/PRS-1");
    expect(screen.getByRole("heading", { name: "Cases" })).toBeInTheDocument();
  });
});

describe("sidebar rail", () => {
  it("toggles the rail class, keeps every link text and the focus, sits outside nav#site-nav and stores nothing", async () => {
    const user = userEvent.setup();
    const { container } = shell();
    const toggle = screen.getByRole("button", { name: "Navigation panel" });
    const nav = screen.getByRole("navigation", { name: "Main" });
    const before = within(nav).getAllByRole("link").map((a) => a.textContent);
    expect(nav.contains(toggle)).toBe(false);
    expect(toggle.closest(".sidebar")).not.toBeNull();
    expect(toggle.getAttribute("aria-controls")).toBe("site-nav");
    expect(nav.id).toBe("site-nav");
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    const shellEl = container.querySelector("div.shell") as HTMLElement;
    expect(shellEl.classList.contains("rail")).toBe(false);
    const expandedGlyph = toggle.querySelector("path")?.getAttribute("d");

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(shellEl.classList.contains("rail")).toBe(true);
    expect(within(nav).getAllByRole("link").map((a) => a.textContent)).toEqual(before);
    expect(document.activeElement).toBe(toggle);
    expect(toggle.querySelector("path")?.getAttribute("d")).not.toBe(expandedGlyph);

    await user.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(shellEl.classList.contains("rail")).toBe(false);
    for (const s of storage) expect(s).not.toHaveBeenCalled();
  });
});

describe("push sidebar (below 900 px)", () => {
  it("opens from the Menu button, moves focus to the active link and closes on Escape, returning focus to the button", async () => {
    const user = userEvent.setup();
    const { container } = shell();
    const menu = screen.getByRole("button", { name: "Menu" });
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    expect(menu.getAttribute("aria-controls")).toBe("site-nav");
    await user.click(menu);
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector("div.shell")?.classList.contains("nav-open")).toBe(true);
    expect(container.querySelector(".scrim")).toBeNull();
    expect((document.activeElement as HTMLElement).textContent).toBe("Cases");
    await user.keyboard("{Escape}");
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector("div.shell")?.classList.contains("nav-open")).toBe(false);
    expect(document.activeElement).toBe(menu);
  });

  it("closes when the route changes, a second Menu click closes it, a click in the content does not close it, and there is no scrim", async () => {
    const user = userEvent.setup();
    const { container } = shell();
    const menu = screen.getByRole("button", { name: "Menu" });
    await user.click(menu);
    expect(container.querySelector(".scrim")).toBeNull();
    await user.click(container.querySelector("main") as HTMLElement);
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    await user.click(menu);
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    await user.click(menu);
    expect(menu.getAttribute("aria-expanded")).toBe("true");
    act(() => { window.location.hash = "#/queue"; window.dispatchEvent(new HashChangeEvent("hashchange")); });
    expect(menu.getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector("div.shell")?.classList.contains("nav-open")).toBe(false);
  });

  it("covers nothing and traps nothing: no inert content, no aria-modal, no storage, Menu keeps aria-controls", async () => {
    const user = userEvent.setup();
    const { container } = shell();
    const menu = screen.getByRole("button", { name: "Menu" });
    await user.click(menu);
    expect(container.querySelector(".content")?.hasAttribute("inert")).toBe(false);
    expect(container.querySelector("[inert]")).toBeNull();
    expect(container.querySelector("[aria-modal]")).toBeNull();
    expect(menu.getAttribute("aria-controls")).toBe("site-nav");
    expect(container.querySelector("nav#site-nav")).not.toBeNull();
    await user.click(menu);
    for (const s of storage) expect(s).not.toHaveBeenCalled();
  });
});

describe("dark mode switch", () => {
  it("flips data-theme and aria-checked in memory and never touches storage", async () => {
    const user = userEvent.setup();
    shell();
    const sw = screen.getByRole("switch", { name: "Dark mode" });
    expect(sw.getAttribute("aria-checked")).toBe("false");
    const regular = sw.querySelector("path")?.getAttribute("d");
    await user.click(sw);
    expect(sw.getAttribute("aria-checked")).toBe("true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(sw.querySelector("path")?.getAttribute("d")).not.toBe(regular);
    await user.click(sw);
    expect(sw.getAttribute("aria-checked")).toBe("false");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    for (const s of storage) expect(s).not.toHaveBeenCalled();
    expect(document.cookie).toBe("");
  });
});

describe("app bar", () => {
  it("is the first landmark after the skip link and carries the title as plain text, once, not as a heading", () => {
    const { container } = shell(ME, () => undefined);
    expect(container.firstElementChild?.classList.contains("skip")).toBe(true);
    expect(container.children[1]?.tagName).toBe("HEADER");
    expect(container.children[1]?.classList.contains("appbar")).toBe(true);
    const brand = container.querySelector("span.brand") as HTMLElement;
    expect(brand.textContent).toBe(TITLE);
    expect(screen.getAllByText(TITLE)).toHaveLength(1);
    expect(screen.queryByRole("heading", { name: /Agentic Trade-finance/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(screen.getByText("tf.user@demo.test")).toBeInTheDocument();
  });

  it("shows the O1 logo once, decorative, before the title, outside both navigation landmarks", () => {
    const { container } = shell();
    const logos = container.querySelectorAll(".logo");
    expect(logos).toHaveLength(1);
    const logo = logos[0] as HTMLElement;
    const brand = container.querySelector("span.brand") as HTMLElement;
    expect(logo.parentElement?.classList.contains("appbar")).toBe(true);
    expect(logo.nextElementSibling).toBe(brand);
    expect(logo.closest("nav")).toBeNull();
    expect(logo.getAttribute("aria-hidden")).toBe("true");
    const svg = logo.querySelector("svg");
    expect(svg?.getAttribute("aria-hidden")).toBe("true");
    expect(svg?.getAttribute("focusable")).toBe("false");
    expect(svg?.querySelectorAll("path")).toHaveLength(1);
    expect(svg?.querySelector("path")?.getAttribute("d")).toBe(LOGO_PATH);
    expect(svg?.querySelector("title")).toBeNull();
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.queryByRole("heading", { name: /logo/i })).toBeNull();
    expect(brand.textContent).toBe(TITLE);
  });

  it("has no demo banner on any state", () => {
    for (const me of [ME, null]) {
      const { unmount } = shell(me);
      expect(screen.queryByText(/Demo posture, synthetic data only/)).toBeNull();
      expect(screen.queryByRole("note", { name: /demo posture/i })).toBeNull();
      unmount();
    }
  });

  it("keeps the disclosures region open", () => {
    shell();
    const region = screen.getByRole("region", { name: /disclosures and deviations/i });
    expect(region.querySelector("details")?.open).toBe(true);
  });
});
