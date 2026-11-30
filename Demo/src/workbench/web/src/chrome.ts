import type { IconName } from "./icons";
import type { Route } from "./router";

/**
 * Pure helpers for the application frame: sidebar sections, the active link and the breadcrumb trail.
 * They take the visible nav items (so every label still comes from the single `NAV` source in Layout.tsx) and the current route.
 * The sections and the icon names are separate maps keyed by `href`: `NAV` and `navItems()` keep exactly `{ href, label }`.
 */
export interface NavLink {
  href: string;
  label: string;
}

export interface NavSectionLink extends NavLink {
  icon: IconName;
}

export interface NavSection {
  id: string;
  label: string;
  links: NavSectionLink[];
}

export interface Crumb {
  label: string;
  /** A parent crumb with a page of its own links to it; a section crumb is plain text; the last crumb is the current page. */
  href?: string;
}

const SECTION_ORDER = ["cases", "approvals", "operations", "bank-systems", "administration"] as const;
type SectionId = (typeof SECTION_ORDER)[number];

const SECTION_LABEL: Record<SectionId, string> = {
  cases: "Cases",
  approvals: "Approvals",
  operations: "Operations",
  "bank-systems": "Bank systems",
  administration: "Administration",
};

/** Section and icon of every navigation link, keyed by the link's `href`. */
export const NAV_META: Record<string, { section: SectionId; icon: IconName }> = {
  "#/": { section: "cases", icon: "briefcase" },
  "#/intake": { section: "cases", icon: "document_arrow_up" },
  "#/sharia": { section: "approvals", icon: "scales" },
  "#/compliance": { section: "approvals", icon: "shield_checkmark" },
  "#/approver": { section: "approvals", icon: "checkmark_circle" },
  "#/payments": { section: "operations", icon: "payment" },
  "#/queue": { section: "operations", icon: "calendar_clock" },
  "#/escalations": { section: "operations", icon: "arrow_circle_up" },
  "#/kpi": { section: "operations", icon: "data_bar_vertical" },
  "#/agents": { section: "operations", icon: "bot" },
  "#/replay": { section: "operations", icon: "history" },
  "#/console/tf": { section: "bank-systems", icon: "globe" },
  "#/console/cbs": { section: "bank-systems", icon: "lock_closed" },
  "#/console/aml": { section: "bank-systems", icon: "shield_error" },
  "#/console/pay": { section: "bank-systems", icon: "arrow_swap" },
  "#/console/scr": { section: "bank-systems", icon: "person_search" },
  "#/admin/lists": { section: "administration", icon: "text_bullet_list" },
  "#/notices": { section: "administration", icon: "alert" },
};

/** Groups the visible links into sections (empty sections are omitted; a link without an entry in `NAV_META` is left out of the sidebar). */
export function navSections(items: readonly NavLink[]): NavSection[] {
  return SECTION_ORDER.flatMap((id) => {
    const links = items.flatMap((n) => {
      const meta = NAV_META[n.href];
      return meta && meta.section === id ? [{ ...n, icon: meta.icon }] : [];
    });
    return links.length > 0 ? [{ id, label: SECTION_LABEL[id], links }] : [];
  });
}

const GATE_HREF: Record<string, string> = { G1: "#/", G2: "#/sharia", HSA: "#/sharia", G3: "#/compliance", G4: "#/approver" };

/** The `href` of the sidebar link that owns the current route family, or null (not found). */
export function activeHref(route: Route): string | null {
  switch (route.name) {
    case "cases":
    case "case":
    case "review":
    case "examination":
      return "#/";
    case "gate":
      return GATE_HREF[route.params["gate"] ?? ""] ?? "#/";
    case "intake":
      return "#/intake";
    case "sharia":
    case "compliance":
    case "approver":
    case "payments":
    case "queue":
    case "escalations":
    case "kpi":
    case "agents":
    case "notices":
      return `#/${route.name}`;
    case "replay":
      return "#/replay";
    case "console":
      return `#/console/${route.params["service"] ?? ""}`;
    case "lists":
      return "#/admin/lists";
    default:
      return null;
  }
}

const CONSOLE_NAME: Record<string, string> = { tf: "Trade finance", cbs: "Holds", aml: "AML", pay: "Payment hub", scr: "Screening" };

/** The breadcrumb trail, from the route only. The last crumb is the current page. */
export function breadcrumb(items: readonly NavLink[], route: Route): Crumb[] {
  const ref = route.params["ref"];
  const labelOf = (href: string): string | null => items.find((n) => n.href === href)?.label ?? null;
  const section = (href: string): Crumb | null => {
    const meta = NAV_META[href];
    return meta ? { label: SECTION_LABEL[meta.section] } : null;
  };
  const withSection = (href: string, label: string | null): Crumb[] => {
    const parent = section(href);
    return parent && label ? [parent, { label }] : [];
  };
  const casesTrail = (): Crumb[] => (ref ? [{ label: "Cases", href: "#/" }, { label: `Case ${ref}`, href: `#/cases/${ref}` }] : [{ label: "Cases", href: "#/" }]);
  switch (route.name) {
    case "cases":
      return [{ label: "Cases" }];
    case "case":
      return [{ label: "Cases", href: "#/" }, { label: `Case ${ref ?? ""}` }];
    case "intake":
      return ref ? [...casesTrail(), { label: "Register and upload" }] : [{ label: "Register and upload" }];
    case "review":
      return [...casesTrail(), { label: "Field review" }];
    case "examination":
      return [...casesTrail(), { label: "Examination" }];
    case "gate": {
      const gate = route.params["gate"] ?? "";
      return [...casesTrail(), { label: gate === "HSA" ? "HSA ruling" : `Gate ${gate}` }];
    }
    case "sharia":
    case "compliance":
    case "approver":
    case "payments":
    case "queue":
    case "escalations":
    case "kpi":
    case "agents":
    case "notices": {
      const href = `#/${route.name}`;
      return withSection(href, labelOf(href));
    }
    case "lists":
      return withSection("#/admin/lists", labelOf("#/admin/lists"));
    case "replay": {
      const base = withSection("#/replay", labelOf("#/replay"));
      if (base.length === 0) return base;
      return ref ? [base[0] as Crumb, { label: base[1]?.label ?? "", href: "#/replay" }, { label: ref }] : base;
    }
    case "console": {
      const service = route.params["service"] ?? "";
      const name = CONSOLE_NAME[service];
      return name && labelOf(`#/console/${service}`) ? [{ label: SECTION_LABEL["bank-systems"] }, { label: name }] : [];
    }
    default:
      return [];
  }
}
