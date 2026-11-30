import { InteractionRequiredAuthError, PublicClientApplication, type AccountInfo } from "@azure/msal-browser";

/** Public sign-in values served by the API as /config.json (tenant, workbench client ID, scope). No secret is involved. */
export interface SpaConfig {
  tenantId: string;
  clientId: string;
  authority: string;
  scope: string;
}

export interface Session {
  upn: string;
  name: string;
}

/** The sign-in surface the app depends on. MsalAuth is the real implementation; tests use a fake. */
export interface AuthClient {
  session(): Session | null;
  signIn(): Promise<void>;
  signOut(): Promise<void>;
  /** Access token for the workbench API from the MSAL cache or a silent refresh. Never used for signing. */
  token(): Promise<string>;
  /**
   * Step-up for gate signing, stop and re-arm (interfaces section 4.4): an interactive request with `prompt=login` and a positive `max_age` (`STEP_UP_MAX_AGE_SECONDS`).
   * `max_age=0` is never sent: it cannot be satisfied after the credential step, so Entra loops back to the sign-in prompt (seen with a Temporary Access Pass).
   * It never reads the token cache; the returned token is used for the one action and not kept by the app.
   */
  stepUp(): Promise<string>;
}

export class StepUpError extends Error {
  constructor(public readonly code: "POPUP_BLOCKED" | "CANCELLED" | "STALE" | "FAILED") {
    super(code);
  }
}

/** Seconds of `auth_time` age the SPA accepts before it sends a step-up token (the server allows 300 s plus 60 s of skew). */
export const MAX_STEP_UP_AGE_SECONDS = 240;

/** `max_age` of the step-up request: positive (never 0), long enough for a slow Temporary Access Pass or MFA entry, and below `MAX_STEP_UP_AGE_SECONDS`. */
export const STEP_UP_MAX_AGE_SECONDS = 180;

export function decodeClaims(jwt: string): Record<string, unknown> {
  const part = jwt.split(".")[1];
  if (!part) return {};
  try {
    const padded = part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "=");
    const json = new TextDecoder().decode(Uint8Array.from(atob(padded), (c) => c.charCodeAt(0)));
    const value: unknown = JSON.parse(json);
    return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** The step-up token must carry a fresh `auth_time`; a token without one, or an old one, is never sent. */
export function assertFreshAuthTime(accessToken: string, nowSeconds: number = Date.now() / 1000): void {
  const authTime = decodeClaims(accessToken)["auth_time"];
  if (typeof authTime !== "number" || nowSeconds - authTime > MAX_STEP_UP_AGE_SECONDS || authTime - nowSeconds > 60) {
    throw new StepUpError("STALE");
  }
}

export class MsalAuth implements AuthClient {
  private account: AccountInfo | null = null;

  private constructor(
    private readonly msal: PublicClientApplication,
    private readonly cfg: SpaConfig,
  ) {}

  /** Creates the MSAL client (authorization code flow with PKCE), completes a pending redirect and picks the signed-in account. */
  static async create(cfg: SpaConfig, origin: string = window.location.origin): Promise<MsalAuth> {
    const msal = new PublicClientApplication({
      auth: { clientId: cfg.clientId, authority: cfg.authority, redirectUri: `${origin}/`, postLogoutRedirectUri: `${origin}/` },
      cache: { cacheLocation: "sessionStorage" },
    });
    await msal.initialize();
    const auth = new MsalAuth(msal, cfg);
    const redirected = await msal.handleRedirectPromise();
    auth.account = redirected?.account ?? msal.getAllAccounts()[0] ?? null;
    if (auth.account) msal.setActiveAccount(auth.account);
    return auth;
  }

  session(): Session | null {
    return this.account ? { upn: this.account.username, name: this.account.name ?? this.account.username } : null;
  }

  async signIn(): Promise<void> {
    await this.msal.loginRedirect({ scopes: [this.cfg.scope], prompt: "select_account" });
  }

  async signOut(): Promise<void> {
    await this.msal.logoutRedirect({ account: this.account ?? undefined });
  }

  async token(): Promise<string> {
    if (!this.account) throw new Error("not signed in");
    try {
      return (await this.msal.acquireTokenSilent({ scopes: [this.cfg.scope], account: this.account })).accessToken;
    } catch (error) {
      if (error instanceof InteractionRequiredAuthError) {
        await this.msal.acquireTokenRedirect({ scopes: [this.cfg.scope], account: this.account });
      }
      throw error;
    }
  }

  async stepUp(): Promise<string> {
    if (!this.account) throw new Error("not signed in");
    try {
      const result = await this.msal.acquireTokenPopup({
        scopes: [this.cfg.scope],
        account: this.account,
        prompt: "login",
        extraQueryParameters: { max_age: String(STEP_UP_MAX_AGE_SECONDS) },
      });
      assertFreshAuthTime(result.accessToken);
      return result.accessToken;
    } catch (error) {
      if (error instanceof StepUpError) throw error;
      const code = (error as { errorCode?: string }).errorCode ?? "";
      if (code.includes("popup_window_error") || code.includes("empty_window_error")) throw new StepUpError("POPUP_BLOCKED");
      if (code.includes("user_cancelled") || code.includes("popup_closed")) throw new StepUpError("CANCELLED");
      throw new StepUpError("FAILED");
    }
  }
}

export async function loadConfig(fetchImpl: typeof fetch = (...a) => fetch(...a)): Promise<SpaConfig> {
  const response = await fetchImpl("/config.json", { cache: "no-store" });
  if (!response.ok) throw new Error("the sign-in configuration is not available");
  const value = (await response.json()) as Partial<SpaConfig>;
  if (!value.tenantId || !value.clientId || !value.authority || !value.scope) throw new Error("the sign-in configuration is incomplete");
  return value as SpaConfig;
}
