import type { AuthClient } from "./auth";

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    public readonly detail: string = "",
    public readonly extra: Record<string, unknown> = {},
  ) {
    super(`${status} ${code}`);
  }
}

type Fetch = typeof fetch;

/** Same-origin API client. Every call carries the user's access token as a bearer token; the step-up token of a signing action is passed explicitly and used once. */
export class Api {
  constructor(
    private readonly auth: Pick<AuthClient, "token">,
    private readonly fetchImpl: Fetch = (...a) => fetch(...a),
  ) {}

  private async send(method: string, path: string, init: { body?: BodyInit; contentType?: string; token?: string } = {}): Promise<Response> {
    const token = init.token ?? (await this.auth.token());
    const headers: Record<string, string> = { Authorization: `Bearer ${token}`, Accept: "application/json" };
    if (init.contentType) headers["Content-Type"] = init.contentType;
    let response: Response;
    try {
      response = await this.fetchImpl(path, { method, headers, body: init.body, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer" });
    } catch {
      throw new ApiError(0, "NETWORK", "the workbench could not be reached");
    }
    if (!response.ok) {
      let body: Record<string, unknown> = {};
      try {
        body = (await response.json()) as Record<string, unknown>;
      } catch {
        /* an empty or non-JSON error body */
      }
      const { error, detail, ...extra } = body;
      throw new ApiError(response.status, typeof error === "string" ? error : "ERROR", typeof detail === "string" ? detail : "", extra);
    }
    return response;
  }

  async get<T>(path: string): Promise<T> {
    return (await (await this.send("GET", path)).json()) as T;
  }

  async post<T>(path: string, body?: unknown, token?: string): Promise<T> {
    return (await (await this.send("POST", path, { body: JSON.stringify(body ?? {}), contentType: "application/json", token })).json()) as T;
  }

  async put<T>(path: string, body: unknown): Promise<T> {
    return (await (await this.send("PUT", path, { body: JSON.stringify(body), contentType: "application/json" })).json()) as T;
  }

  /** A page image: fetched with the bearer token (an <img src> cannot send one) and shown through a blob URL. */
  async blob(path: string): Promise<Blob> {
    return (await this.send("GET", path)).blob();
  }

  async upload<T>(path: string, file: Blob, contentType: string): Promise<T> {
    return (await (await this.send("POST", path, { body: file, contentType })).json()) as T;
  }
}

/** What the person is told for a code the API can answer. Unknown codes show the code itself (codes are fixed strings, never document text). */
export const MESSAGES: Record<string, string> = {
  STALE_AUTH: "Your sign-in is older than five minutes. Re-authenticate and try again.",
  SELF_APPROVAL: "You edited a finding of this presentation, so you cannot approve it. Another Examiner must (maker-checker).",
  PRIOR_SIGNER: "You already signed an earlier gate of this presentation, so you cannot sign the second approval.",
  SAME_PERSON_G2_G3: "The same person cannot sign both the Sharia gate and the release gate.",
  ROLE_NOT_ALLOWED: "Your role cannot do this.",
  NO_OPEN_GATE: "There is no open gate to sign.",
  GATE_CHANGED: "The gate changed while you were reading it. Reload and read the evidence again.",
  INVALID_DECISION: "That decision is not offered for this gate.",
  HSA_REFERENCE_REQUIRED: "The ruling needs the HSA reference.",
  TOKEN_NOT_YOURS: "That signed decision belongs to somebody else.",
  EVENT_NOT_RAISED: "The decision is signed and stored, but the workflow did not receive it yet. Send it again (this does not sign twice).",
  REVIEW_INCOMPLETE: "Every field needs an explicit confirm, edit or reject before the review can be completed.",
  QUARANTINED: "This file is quarantined and is not shown.",
  UNSUPPORTED_TYPE: "Only PDF, PNG, JPEG and TIFF files are accepted.",
  TYPE_MISMATCH: "The file content does not match its type.",
  TOO_LARGE: "The file is larger than the size limit.",
  EMPTY_FILE: "The file is empty.",
  KS_UNCONFIRMED: "The first switch (layer 1) is set, but the gateway did not confirm the new value in time. A stop stays effective; a re-arm leaves the agent stopped.",
  KS_WRITE_FAILED: "The gateway (layer 2) could not be written, for example during a platform upgrade of the API gateway, after several attempts. A stop stays effective inside the workflow only (layer 1): try the stop again when the gateway is back, or re-arm. A re-arm leaves the agent stopped.",
  KS_READ_FAILED: "The gateway value could not be read back. Check the agent list, then try again.",
  KS_NOT_CONFIGURED: "The kill switch is not configured for the gateway. Tell the platform team.",
  UPSTREAM_UNAVAILABLE: "A back-end service could not be reached.",
  UPSTREAM_TIMEOUT: "A back-end service did not answer in time.",
  UPSTREAM_ERROR: "A back-end service failed.",
  NOT_FOUND: "Not found.",
  VALIDATION: "The input is not valid.",
  NETWORK: "The workbench could not be reached.",
  VALUE_REQUIRED: "An edit needs the corrected value.",
  NO_CHANGE: "The value is the extracted value: confirm it instead.",
  INVALID_VALUE: "The value is not valid for this field.",
  NOTHING_TO_REJECT: "An absent field is confirmed as absent or given a value.",
  OPEN_HOLD: "A hold is still open on this presentation.",
  FIELDS_LOCKED: "Locked: the workflow accepted this field review as complete, so the examination input is frozen and no field can be changed any more.",
  NOT_IN_MANUAL_QUEUE: "This case is not in the manual queue (any more).",
  MANUAL_RESUME_LIMIT: "The limit of resume requests for this presentation is used up. The officer completes the case by hand.",
  AGENT_STOPPED: "That agent is stopped (kill switch). Re-arm it first, then ask again.",
  CASE_STOPPED: "The case is stopped; it cannot be resumed.",
  CASE_CLOSED: "The case is closed.",
  NOTHING_TO_RESUME: "Nothing in this case can be run again.",
};

export function describe(error: unknown): string {
  if (error instanceof ApiError) return MESSAGES[error.code] ?? (error.detail ? `${error.code}: ${error.detail}` : error.code);
  return error instanceof Error ? error.message : "Something went wrong.";
}
