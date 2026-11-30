import { useEffect, useState } from "react";

/** A small hash router (`#/cases/PRS-1`): no server route is needed, so the API serves one index.html and nothing else under `/`. */
export interface Route {
  name: string;
  params: Record<string, string>;
}

const PATTERNS: { name: string; pattern: RegExp; keys: string[] }[] = [
  { name: "cases", pattern: /^\/?$/, keys: [] },
  { name: "case", pattern: /^\/cases\/([A-Za-z0-9._-]{1,32})$/, keys: ["ref"] },
  { name: "intake", pattern: /^\/intake(?:\/([A-Za-z0-9._-]{1,32}))?$/, keys: ["ref"] },
  { name: "review", pattern: /^\/review\/([A-Za-z0-9._-]{1,32})$/, keys: ["ref"] },
  { name: "examination", pattern: /^\/examination\/([A-Za-z0-9._-]{1,32})$/, keys: ["ref"] },
  { name: "gate", pattern: /^\/gate\/([A-Za-z0-9._-]{1,32})\/(G1|G2|G3|G4|HSA)$/, keys: ["ref", "gate"] },
  { name: "sharia", pattern: /^\/sharia$/, keys: [] },
  { name: "compliance", pattern: /^\/compliance$/, keys: [] },
  { name: "approver", pattern: /^\/approver$/, keys: [] },
  { name: "payments", pattern: /^\/payments$/, keys: [] },
  { name: "queue", pattern: /^\/queue$/, keys: [] },
  { name: "escalations", pattern: /^\/escalations$/, keys: [] },
  { name: "kpi", pattern: /^\/kpi$/, keys: [] },
  { name: "agents", pattern: /^\/agents$/, keys: [] },
  { name: "replay", pattern: /^\/replay(?:\/([A-Za-z0-9._-]{1,32}))?$/, keys: ["ref"] },
  { name: "console", pattern: /^\/console\/(tf|cbs|aml|pay|scr)$/, keys: ["service"] },
  { name: "notices", pattern: /^\/notices$/, keys: [] },
  { name: "lists", pattern: /^\/admin\/lists$/, keys: [] },
];

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#/, "");
  for (const p of PATTERNS) {
    const m = p.pattern.exec(path);
    if (m) {
      const params: Record<string, string> = {};
      p.keys.forEach((k, i) => {
        const v = m[i + 1];
        if (v) params[k] = v;
      });
      return { name: p.name, params };
    }
  }
  return { name: "notfound", params: {} };
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}

export const href = {
  cases: "#/",
  case: (ref: string) => `#/cases/${ref}`,
  intake: (ref?: string) => (ref ? `#/intake/${ref}` : "#/intake"),
  review: (ref: string) => `#/review/${ref}`,
  examination: (ref: string) => `#/examination/${ref}`,
  gate: (ref: string, gate: string) => (gate === "G1" ? `#/examination/${ref}` : `#/gate/${ref}/${gate}`),
};

/** A notice deep link may only point into this app: `/#/cases/PRS-1` becomes the hash route; anything else is ignored. */
export function localHash(deepLink: string | null): string | null {
  if (!deepLink) return null;
  const m = /^\/?#(\/[A-Za-z0-9._\/-]{0,100})$/.exec(deepLink);
  return m ? `#${m[1]}` : null;
}
