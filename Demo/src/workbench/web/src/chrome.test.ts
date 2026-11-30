import { describe, expect, it } from "vitest";
import { NAV_META, activeHref, breadcrumb, navSections } from "./chrome";
import { ICON_NAMES } from "./icons";
import { navItems } from "./Layout";
import { parseRoute } from "./router";

const ALL_CAPABILITIES = ["cases", "intake", "sharia", "compliance", "approver", "payments", "queue", "escalations", "kpi", "agents", "replay", "console:tf", "console:cbs", "console:aml", "console:pay", "console:scr", "lists", "notices"];
const ITEMS = navItems(ALL_CAPABILITIES);
const trail = (hash: string, items = ITEMS) => breadcrumb(items, parseRoute(hash)).map((c) => c.label);

describe("navigation sections", () => {
  it("groups every visible link into the five sections with the labels verbatim", () => {
    const sections = navSections(ITEMS);
    expect(sections.map((s) => s.label)).toEqual(["Cases", "Approvals", "Operations", "Bank systems", "Administration"]);
    expect(sections.map((s) => s.links.map((l) => l.label))).toEqual([
      ["Cases", "Register and upload"],
      ["Sharia board", "Compliance", "Second approval"],
      ["Payments operations", "Deadline queue", "Escalations", "KPI", "Agent switches", "Case replay"],
      ["Bank systems: trade finance", "Bank systems: holds", "Bank systems: AML", "Bank systems: payment hub", "Bank systems: screening"],
      ["Screening lists", "Notices"],
    ]);
  });

  it("omits sections with no visible link", () => {
    expect(navSections(navItems(["cases"])).map((s) => s.label)).toEqual(["Cases"]);
    expect(navSections(navItems(["cases", "approver", "notices"])).map((s) => s.label)).toEqual(["Cases", "Approvals", "Administration"]);
    expect(navSections([])).toEqual([]);
  });

  it("keeps the navItems output objects to exactly { href, label }", () => {
    for (const n of ITEMS) expect(Object.keys(n).sort()).toEqual(["href", "label"]);
  });

  it("drift guard: every link navItems can return has a section and an icon that exists in icons.tsx", () => {
    expect(ITEMS).toHaveLength(18);
    for (const n of ITEMS) {
      const meta = NAV_META[n.href];
      expect(meta, n.href).toBeDefined();
      expect(ICON_NAMES, n.href).toContain(meta?.icon);
    }
    expect(Object.keys(NAV_META).sort()).toEqual(ITEMS.map((n) => n.href).sort());
  });
});

describe("active link", () => {
  const active = (hash: string) => activeHref(parseRoute(hash));
  it("keeps the Cases link for case, review, examination and G1 routes", () => {
    for (const h of ["#/", "#/cases/PRS-1", "#/review/PRS-1", "#/examination/PRS-1"]) expect(active(h), h).toBe("#/");
  });
  it("maps gates to their inbox", () => {
    expect(active("#/gate/PRS-1/G2")).toBe("#/sharia");
    expect(active("#/gate/PRS-1/HSA")).toBe("#/sharia");
    expect(active("#/gate/PRS-1/G3")).toBe("#/compliance");
    expect(active("#/gate/PRS-1/G4")).toBe("#/approver");
    expect(active("#/gate/PRS-1/G1")).toBe("#/");
  });
  it("maps the other families", () => {
    expect(active("#/intake")).toBe("#/intake");
    expect(active("#/intake/PRS-1")).toBe("#/intake");
    expect(active("#/queue")).toBe("#/queue");
    expect(active("#/replay/PRS-1")).toBe("#/replay");
    expect(active("#/console/aml")).toBe("#/console/aml");
    expect(active("#/admin/lists")).toBe("#/admin/lists");
    expect(active("#/notices")).toBe("#/notices");
    expect(active("#/nowhere")).toBeNull();
  });
});

describe("breadcrumb", () => {
  it("builds the trail of every route from the route alone", () => {
    expect(trail("#/")).toEqual(["Cases"]);
    expect(trail("#/cases/PRS-1")).toEqual(["Cases", "Case PRS-1"]);
    expect(trail("#/intake")).toEqual(["Register and upload"]);
    expect(trail("#/intake/PRS-1")).toEqual(["Cases", "Case PRS-1", "Register and upload"]);
    expect(trail("#/review/PRS-1")).toEqual(["Cases", "Case PRS-1", "Field review"]);
    expect(trail("#/examination/PRS-1")).toEqual(["Cases", "Case PRS-1", "Examination"]);
    expect(trail("#/gate/PRS-1/G4")).toEqual(["Cases", "Case PRS-1", "Gate G4"]);
    expect(trail("#/gate/PRS-1/HSA")).toEqual(["Cases", "Case PRS-1", "HSA ruling"]);
    expect(trail("#/sharia")).toEqual(["Approvals", "Sharia board"]);
    expect(trail("#/compliance")).toEqual(["Approvals", "Compliance"]);
    expect(trail("#/approver")).toEqual(["Approvals", "Second approval"]);
    expect(trail("#/payments")).toEqual(["Operations", "Payments operations"]);
    expect(trail("#/queue")).toEqual(["Operations", "Deadline queue"]);
    expect(trail("#/escalations")).toEqual(["Operations", "Escalations"]);
    expect(trail("#/kpi")).toEqual(["Operations", "KPI"]);
    expect(trail("#/agents")).toEqual(["Operations", "Agent switches"]);
    expect(trail("#/replay")).toEqual(["Operations", "Case replay"]);
    expect(trail("#/replay/PRS-1")).toEqual(["Operations", "Case replay", "PRS-1"]);
    expect(trail("#/console/aml")).toEqual(["Bank systems", "AML"]);
    expect(trail("#/console/tf")).toEqual(["Bank systems", "Trade finance"]);
    expect(trail("#/admin/lists")).toEqual(["Administration", "Screening lists"]);
    expect(trail("#/notices")).toEqual(["Administration", "Notices"]);
  });

  it("has no breadcrumb for a page that does not exist", () => {
    expect(trail("#/nowhere")).toEqual([]);
  });

  it("links the parents, leaves a section crumb as plain text and does not link the last crumb", () => {
    const c = breadcrumb(ITEMS, parseRoute("#/gate/PRS-1/G4"));
    expect(c.map((x) => x.href)).toEqual(["#/", "#/cases/PRS-1", undefined]);
    const s = breadcrumb(ITEMS, parseRoute("#/queue"));
    expect(s.map((x) => x.href)).toEqual([undefined, undefined]);
    const r = breadcrumb(ITEMS, parseRoute("#/replay/PRS-1"));
    expect(r.map((x) => x.href)).toEqual([undefined, "#/replay", undefined]);
  });

  it("omits a nav-page crumb the person is not offered (no label to show)", () => {
    expect(trail("#/queue", navItems(["cases"]))).toEqual([]);
  });
});
