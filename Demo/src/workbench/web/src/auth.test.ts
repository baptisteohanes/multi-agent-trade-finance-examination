import { beforeEach, describe, expect, it, vi } from "vitest";

const msalMock = vi.hoisted(() => {
  const calls: Record<string, unknown[][]> = {};
  const record = (name: string, ...args: unknown[]) => {
    (calls[name] ??= []).push(args);
  };
  const state = { account: { username: "tf.examiner@demo.test", name: "Examiner" } as unknown, popupToken: "", popupError: undefined as unknown, config: undefined as unknown };
  class PublicClientApplication {
    constructor(config: unknown) {
      state.config = config;
    }
    async initialize() { record("initialize"); }
    async handleRedirectPromise() { return null; }
    getAllAccounts() { return state.account ? [state.account] : []; }
    setActiveAccount(a: unknown) { record("setActiveAccount", a); }
    async loginRedirect(r: unknown) { record("loginRedirect", r); }
    async logoutRedirect(r: unknown) { record("logoutRedirect", r); }
    async acquireTokenSilent(r: unknown) { record("acquireTokenSilent", r); return { accessToken: "silent-token" }; }
    async acquireTokenRedirect(r: unknown) { record("acquireTokenRedirect", r); }
    async acquireTokenPopup(r: unknown) {
      record("acquireTokenPopup", r);
      if (state.popupError) throw state.popupError;
      return { accessToken: state.popupToken };
    }
  }
  class InteractionRequiredAuthError extends Error {}
  return { calls, state, PublicClientApplication, InteractionRequiredAuthError };
});

vi.mock("@azure/msal-browser", () => ({ PublicClientApplication: msalMock.PublicClientApplication, InteractionRequiredAuthError: msalMock.InteractionRequiredAuthError }));

import { MAX_STEP_UP_AGE_SECONDS, MsalAuth, STEP_UP_MAX_AGE_SECONDS, StepUpError, assertFreshAuthTime, decodeClaims, loadConfig } from "./auth";

const CFG = { tenantId: "t", clientId: "c", authority: "https://login.microsoftonline.com/t", scope: "api://tf-workbench-demo/access_as_user" };

function jwt(claims: Record<string, unknown>): string {
  const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return `${b64({ alg: "none" })}.${b64(claims)}.sig`;
}
const now = () => Math.floor(Date.now() / 1000);

beforeEach(() => {
  for (const k of Object.keys(msalMock.calls)) delete msalMock.calls[k];
  msalMock.state.popupError = undefined;
});

describe("token helpers", () => {
  it("decodes claims and survives garbage", () => {
    expect(decodeClaims(jwt({ auth_time: 5, roles: ["Examiner"] }))).toEqual({ auth_time: 5, roles: ["Examiner"] });
    expect(decodeClaims("nonsense")).toEqual({});
    expect(decodeClaims("a.%%%.c")).toEqual({});
  });
  it("accepts a fresh auth_time and refuses an old, a future or a missing one", () => {
    const t = now();
    expect(() => assertFreshAuthTime(jwt({ auth_time: t - 5 }), t)).not.toThrow();
    expect(() => assertFreshAuthTime(jwt({ auth_time: t - MAX_STEP_UP_AGE_SECONDS - 1 }), t)).toThrow(StepUpError);
    expect(() => assertFreshAuthTime(jwt({ auth_time: t + 3600 }), t)).toThrow(StepUpError);
    expect(() => assertFreshAuthTime(jwt({}), t)).toThrow(StepUpError);
    expect(MAX_STEP_UP_AGE_SECONDS).toBeLessThan(300);
  });
});

describe("MSAL sign-in against the workbench app registration", () => {
  it("uses the tenant authority, the client ID, the origin as redirect URI and the session cache", async () => {
    const auth = await MsalAuth.create(CFG, "https://wb.example.test");
    expect(msalMock.state.config).toMatchObject({ auth: { clientId: "c", authority: CFG.authority, redirectUri: "https://wb.example.test/" }, cache: { cacheLocation: "sessionStorage" } });
    expect(auth.session()).toEqual({ upn: "tf.examiner@demo.test", name: "Examiner" });
    await auth.signIn();
    expect(msalMock.calls["loginRedirect"]?.[0]?.[0]).toMatchObject({ scopes: [CFG.scope] });
    expect(await auth.token()).toBe("silent-token");
    expect(msalMock.calls["acquireTokenSilent"]?.[0]?.[0]).toMatchObject({ scopes: [CFG.scope] });
  });

  it("step-up is interactive with prompt=login and a positive max_age (never 0), never reads the cache, and returns the fresh token", async () => {
    const auth = await MsalAuth.create(CFG, "https://wb.example.test");
    msalMock.state.popupToken = jwt({ auth_time: now() - 2 });
    const token = await auth.stepUp();
    expect(token).toBe(msalMock.state.popupToken);
    expect(msalMock.calls["acquireTokenPopup"]).toHaveLength(1);
    expect(msalMock.calls["acquireTokenPopup"]?.[0]?.[0]).toMatchObject({ scopes: [CFG.scope], prompt: "login", extraQueryParameters: { max_age: String(STEP_UP_MAX_AGE_SECONDS) } });
    expect(STEP_UP_MAX_AGE_SECONDS).toBeGreaterThan(0);
    expect(STEP_UP_MAX_AGE_SECONDS).toBeLessThan(MAX_STEP_UP_AGE_SECONDS);
    expect(JSON.stringify(msalMock.calls["acquireTokenPopup"]?.[0]?.[0])).not.toContain('"max_age":"0"');
    expect(msalMock.calls["acquireTokenSilent"]).toBeUndefined();
  });

  it("a step-up token without a fresh auth_time is never handed on", async () => {
    const auth = await MsalAuth.create(CFG, "https://wb.example.test");
    for (const claims of [{}, { auth_time: now() - 3600 }]) {
      msalMock.state.popupToken = jwt(claims);
      await expect(auth.stepUp()).rejects.toMatchObject({ code: "STALE" });
    }
  });

  it("maps a blocked or closed pop-up to a clear error", async () => {
    const auth = await MsalAuth.create(CFG, "https://wb.example.test");
    msalMock.state.popupError = Object.assign(new Error("x"), { errorCode: "popup_window_error" });
    await expect(auth.stepUp()).rejects.toMatchObject({ code: "POPUP_BLOCKED" });
    msalMock.state.popupError = Object.assign(new Error("x"), { errorCode: "user_cancelled" });
    await expect(auth.stepUp()).rejects.toMatchObject({ code: "CANCELLED" });
    msalMock.state.popupError = new Error("other");
    await expect(auth.stepUp()).rejects.toMatchObject({ code: "FAILED" });
  });

  it("falls back to an interactive redirect when a silent token needs interaction", async () => {
    const auth = await MsalAuth.create(CFG, "https://wb.example.test");
    const proto = msalMock.PublicClientApplication.prototype as unknown as { acquireTokenSilent: () => Promise<unknown> };
    const original = proto.acquireTokenSilent;
    proto.acquireTokenSilent = async () => { throw new msalMock.InteractionRequiredAuthError("login required"); };
    await expect(auth.token()).rejects.toBeInstanceOf(msalMock.InteractionRequiredAuthError);
    proto.acquireTokenSilent = original;
    expect(msalMock.calls["acquireTokenRedirect"]).toHaveLength(1);
  });
});

describe("sign-in configuration", () => {
  it("loads the public values and refuses an incomplete answer", async () => {
    const ok = vi.fn(async () => new Response(JSON.stringify(CFG), { status: 200 }));
    expect(await loadConfig(ok as unknown as typeof fetch)).toEqual(CFG);
    expect(ok).toHaveBeenCalledWith("/config.json", { cache: "no-store" });
    await expect(loadConfig((async () => new Response("{}", { status: 200 })) as unknown as typeof fetch)).rejects.toThrow(/incomplete/);
    await expect(loadConfig((async () => new Response("", { status: 404 })) as unknown as typeof fetch)).rejects.toThrow(/not available/);
  });
});
