import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { Api } from "./api";
import { StepUpError, type AuthClient } from "./auth";
import type { Me } from "./types";
import { AppContext } from "./ui";

export class FakeAuth implements AuthClient {
  stepUps: string[] = [];
  stepUpToken = "STEP-UP-TOKEN";
  stepUpFails: StepUpError | null = null;
  order: string[] = [];
  session() { return { upn: "tf.user@demo.test", name: "Demo User" }; }
  async signIn() { this.order.push("signIn"); }
  async signOut() { this.order.push("signOut"); }
  async token() { return "USER-TOKEN"; }
  async stepUp() {
    this.order.push("stepUp");
    if (this.stepUpFails) throw this.stepUpFails;
    this.stepUps.push(this.stepUpToken);
    return this.stepUpToken;
  }
}

export interface Call { method: string; url: string; body: unknown; authorization: string }

/** A fetch double that records calls and answers from a route table: `"GET /api/me"` -> JSON body or a function returning a Response. */
export function fakeFetch(routes: Record<string, unknown | ((call: Call) => Response)>) {
  const calls: Call[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit) => {
    const headers = (init.headers ?? {}) as Record<string, string>;
    const body = typeof init.body === "string" ? JSON.parse(init.body) : init.body;
    const call = { method: init.method ?? "GET", url, body, authorization: headers["Authorization"] ?? "" };
    calls.push(call);
    const path = url.split("?")[0] as string;
    const handler = routes[`${call.method} ${url}`] ?? routes[`${call.method} ${path}`];
    if (handler === undefined) return new Response(JSON.stringify({ error: "NOT_FOUND" }), { status: 404 });
    if (typeof handler === "function") return (handler as (c: Call) => Response)(call);
    return new Response(JSON.stringify(handler), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  return { fetchImpl: fetchImpl as unknown as typeof fetch, calls };
}

export const jsonResponse = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

export function makeMe(roles: string[], capabilities: string[]): Me {
  return { oid: "11111111-1111-4111-8111-111111111111", upn: "tf.user@demo.test", roles, capabilities, auth_time: 1, step_up_seconds: 300 };
}

export function renderApp(ui: ReactElement, opts: { roles?: string[]; capabilities?: string[]; routes?: Record<string, unknown | ((call: Call) => Response)>; auth?: FakeAuth } = {}) {
  const auth = opts.auth ?? new FakeAuth();
  const { fetchImpl, calls } = fakeFetch(opts.routes ?? {});
  const api = new Api(auth, fetchImpl);
  const me = makeMe(opts.roles ?? ["Examiner"], opts.capabilities ?? ["cases"]);
  const view = render(<AppContext.Provider value={{ api, auth, me }}>{ui}</AppContext.Provider>);
  return { ...view, auth, calls, api };
}
