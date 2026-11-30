import { useEffect, useMemo, useState } from "react";
import { ApiError, Api, describe } from "./api";
import type { AuthClient } from "./auth";
import { Layout } from "./Layout";
import { AgentsPage } from "./pages/Agents";
import { CasePage, CasesPage } from "./pages/Cases";
import { ConsolePage } from "./pages/Console";
import { ExaminationPage } from "./pages/Examination";
import { GateInbox, GatePage } from "./pages/Gates";
import { IntakePage } from "./pages/Intake";
import { ListsPage, NoticesPage } from "./pages/Notices";
import { EscalationsPage, KpiPage, QueuePage } from "./pages/Operations";
import { PaymentsPage } from "./pages/Payments";
import { ReplayPage } from "./pages/Replay";
import { ReviewPage } from "./pages/Review";
import { useRoute, type Route } from "./router";
import type { Me } from "./types";
import { AppContext, type AppState } from "./ui";

/** The capability a route needs. The list comes from the API for the signed-in roles; it only decides which pages are offered: every API route enforces the role again. */
export function requiredCapability(route: Route): string | null {
  switch (route.name) {
    case "cases": case "case": case "notfound": return null;
    case "gate": return route.params["gate"] === "G2" || route.params["gate"] === "HSA" ? "sharia" : route.params["gate"] === "G3" ? "compliance" : route.params["gate"] === "G4" ? "approver" : "examination";
    case "console": return `console:${route.params["service"] ?? ""}`;
    default: return route.name;
  }
}

export function allowed(route: Route, capabilities: readonly string[]): boolean {
  const needed = requiredCapability(route);
  return needed === null || capabilities.includes(needed);
}

export function Page({ route }: { route: Route }) {
  const ref = route.params["ref"] ?? "";
  switch (route.name) {
    case "cases": return <CasesPage />;
    case "case": return <CasePage presentationRef={ref} />;
    case "intake": return <IntakePage {...(ref ? { presentationRef: ref } : {})} />;
    case "review": return <ReviewPage presentationRef={ref} />;
    case "examination": return <ExaminationPage presentationRef={ref} />;
    case "gate": return <GatePage presentationRef={ref} gate={route.params["gate"] ?? ""} />;
    case "sharia": return <GateInbox owner="sharia" />;
    case "compliance": return <GateInbox owner="compliance" />;
    case "approver": return <GateInbox owner="approver" />;
    case "payments": return <PaymentsPage />;
    case "queue": return <QueuePage />;
    case "escalations": return <EscalationsPage />;
    case "kpi": return <KpiPage />;
    case "agents": return <AgentsPage />;
    case "replay": return <ReplayPage {...(ref ? { presentationRef: ref } : {})} />;
    case "console": return <ConsolePage service={route.params["service"] ?? ""} />;
    case "notices": return <NoticesPage />;
    case "lists": return <ListsPage />;
    default: return <p>This page does not exist.</p>;
  }
}

export function SignedOut({ onSignIn, error }: { onSignIn: () => void; error?: string | null }) {
  return (
    <Layout me={null} upn={null} signaturesAsOf={null}>
      <h1 tabIndex={-1}>Sign in</h1>
      <p>This demo workbench uses your Microsoft Entra ID account in the demo tenant. Each demo user holds one persona role. Synthetic data only.</p>
      <button type="button" onClick={onSignIn}>Sign in with Microsoft</button>
      {error && <p role="alert" className="error">{error}</p>}
    </Layout>
  );
}

export function App({ auth, api }: { auth: AuthClient; api: Api }) {
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [signatures, setSignatures] = useState<string | null>(null);
  const route = useRoute();
  useEffect(() => {
    let live = true;
    api.get<Me>("/api/me").then(
      (m) => live && setMe(m),
      (e: unknown) => live && setError(e instanceof ApiError && e.status === 403 ? "Your account holds no workbench role in this demo tenant." : describe(e)),
    );
    api.get<{ malware_signatures_as_of: string | null }>("/api/system/status").then((s) => live && setSignatures(s.malware_signatures_as_of), () => undefined);
    return () => {
      live = false;
    };
  }, [api]);
  const state = useMemo<AppState | null>(() => (me ? { api, auth, me } : null), [api, auth, me]);
  const session = auth.session();
  useEffect(() => {
    const h1 = document.querySelector("main h1");
    if (h1 instanceof HTMLElement) h1.focus();
  }, [route.name, route.params["ref"]]);

  if (error) return <Layout me={null} upn={session?.upn ?? null} signaturesAsOf={signatures}><p role="alert" className="error">{error}</p><button type="button" onClick={() => void auth.signOut()}>Sign out</button></Layout>;
  if (!state || !me) return <Layout me={null} upn={session?.upn ?? null} signaturesAsOf={signatures}><p role="status">Loading…</p></Layout>;
  return (
    <AppContext.Provider value={state}>
      <Layout me={me} upn={session?.upn ?? me.upn} signaturesAsOf={signatures} onSignOut={() => void auth.signOut()}>
        {allowed(route, me.capabilities) ? <Page route={route} /> : <p role="alert" className="error">This page is not available for your role.</p>}
      </Layout>
    </AppContext.Provider>
  );
}
