import { useEffect, useRef, useState, type ReactNode } from "react";
import { activeHref, breadcrumb, navSections } from "./chrome";
import { Icon } from "./icons";
import { DEVIATIONS, DISCLOSURES, deviationText } from "./labels";
import { Logo } from "./Logo";
import { useRoute } from "./router";
import { useTheme } from "./theme";
import type { Me } from "./types";

const NAV: Record<string, { href: string; label: string }[]> = {
  cases: [{ href: "#/", label: "Cases" }],
  intake: [{ href: "#/intake", label: "Register and upload" }],
  sharia: [{ href: "#/sharia", label: "Sharia board" }],
  compliance: [{ href: "#/compliance", label: "Compliance" }],
  approver: [{ href: "#/approver", label: "Second approval" }],
  payments: [{ href: "#/payments", label: "Payments operations" }],
  queue: [{ href: "#/queue", label: "Deadline queue" }],
  escalations: [{ href: "#/escalations", label: "Escalations" }],
  kpi: [{ href: "#/kpi", label: "KPI" }],
  agents: [{ href: "#/agents", label: "Agent switches" }],
  replay: [{ href: "#/replay", label: "Case replay" }],
  "console:tf": [{ href: "#/console/tf", label: "Bank systems: trade finance" }],
  "console:cbs": [{ href: "#/console/cbs", label: "Bank systems: holds" }],
  "console:aml": [{ href: "#/console/aml", label: "Bank systems: AML" }],
  "console:pay": [{ href: "#/console/pay", label: "Bank systems: payment hub" }],
  "console:scr": [{ href: "#/console/scr", label: "Bank systems: screening" }],
  lists: [{ href: "#/admin/lists", label: "Screening lists" }],
  notices: [{ href: "#/notices", label: "Notices" }],
};

/** The links a person's capabilities (listed by the API for their roles) offer. A link only navigates: every route is checked again by the API. */
export function navItems(capabilities: readonly string[]): { href: string; label: string }[] {
  return capabilities.flatMap((c) => NAV[c] ?? []);
}

export function Disclosures({ signaturesAsOf }: { signaturesAsOf: string | null }) {
  return (
    <section className="disclosures" aria-label="Demo disclosures and deviations from the high-level design">
      <details open>
        <summary>Disclosures and deviations from the high-level design</summary>
        <ul>
          {DISCLOSURES.map((d) => (
            <li key={d}>{d}</li>
          ))}
        </ul>
        <ol>
          {DEVIATIONS.map((d) => (
            <li key={d.n} value={d.n}>
              {deviationText(d, signaturesAsOf)}
            </li>
          ))}
        </ol>
      </details>
    </section>
  );
}

export function Layout(props: { me: Me | null; upn: string | null; signaturesAsOf: string | null; onSignOut?: () => void; children: ReactNode }) {
  const route = useRoute();
  const theme = useTheme();
  // The rail state and the push-sidebar state live in memory only: nothing is stored, a reload returns to the expanded sidebar and the closed push sidebar.
  const [collapsed, setCollapsed] = useState<boolean>(false);
  const [navOpen, setNavOpen] = useState<boolean>(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const items = props.me ? navItems(props.me.capabilities) : [];
  const sections = navSections(items);
  const active = activeHref(route);
  const crumbs = props.me ? breadcrumb(items, route) : [];

  useEffect(() => {
    setNavOpen(false);
  }, [route]);

  useEffect(() => {
    if (!navOpen) return;
    const current = document.querySelector<HTMLElement>('#site-nav a[aria-current="page"]') ?? document.querySelector<HTMLElement>("#site-nav a");
    current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setNavOpen(false);
      menuButton.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [navOpen]);

  const shellClass = ["shell", props.me ? "" : "no-sidebar", collapsed ? "rail" : "", navOpen ? "nav-open" : ""].filter(Boolean).join(" ");

  return (
    <>
      <a className="skip" href="#main">Skip to content</a>
      <header className="appbar">
        {props.me && (
          <button ref={menuButton} type="button" className="menu-btn" aria-expanded={navOpen} aria-controls="site-nav" onClick={() => setNavOpen((o) => !o)}>
            <Icon name="navigation" />
            <span className="menu-label">Menu</span>
          </button>
        )}
        <Logo />
        <span className="brand">Agentic Trade-finance Examination Workbench</span>
        <button type="button" className="theme-switch" role="switch" aria-checked={theme.dark} onClick={theme.toggle}>
          <Icon name="weather_moon" filled={theme.dark} />
          <span>Dark mode</span>
        </button>
        <span className="who">
          {props.upn && <span className="upn">{props.upn}</span>} {props.me && <span className="roles">({props.me.roles.join(", ")})</span>}
          {props.onSignOut && <button type="button" onClick={props.onSignOut}>Sign out</button>}
        </span>
      </header>
      <div className={shellClass}>
        {props.me && (
          <div className="sidebar">
            <div className="rail-bar">
              <button type="button" className="rail-toggle" aria-expanded={!collapsed} aria-controls="site-nav" onClick={() => setCollapsed((c) => !c)}>
                <Icon name={collapsed ? "panel_left_expand" : "panel_left_contract"} />
                <span className="nav-label">Navigation panel</span>
              </button>
            </div>
            <nav aria-label="Main" id="site-nav">
              {sections.map((s) => (
                <div className="nav-group" key={s.id}>
                  <p className="nav-group-label" id={`nav-group-${s.id}`}>{s.label}</p>
                  <ul aria-labelledby={`nav-group-${s.id}`}>
                    {s.links.map((n) => {
                      const current = n.href === active;
                      return (
                        <li key={n.href}>
                          <a href={n.href} {...(current ? { "aria-current": "page" as const } : {})}>
                            <Icon name={n.icon} filled={current} />
                            <span className="nav-label">{n.label}</span>
                          </a>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))}
            </nav>
          </div>
        )}
        <div className="content">
          {crumbs.length > 0 && (
            <nav aria-label="Breadcrumb" className="breadcrumb">
              <ol>
                {crumbs.map((c, i) => {
                  const last = i === crumbs.length - 1;
                  return (
                    <li key={`${i}-${c.label}`}>
                      {last ? <span aria-current="page">{c.label}</span> : c.href ? <a href={c.href}>{c.label}</a> : <span>{c.label}</span>}
                    </li>
                  );
                })}
              </ol>
            </nav>
          )}
          <main id="main">{props.children}</main>
          <footer>
            <Disclosures signaturesAsOf={props.signaturesAsOf} />
          </footer>
        </div>
      </div>
    </>
  );
}
