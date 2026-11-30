import { describe, expect, it, vi } from "vitest";
import { Api, ApiError, MESSAGES, describe as describeError } from "./api";

function api(handler: (url: string, init: RequestInit) => Response | Promise<Response>) {
  const fetchImpl = vi.fn(async (url: string, init: RequestInit) => handler(url, init));
  const token = vi.fn(async () => "USER-TOKEN");
  return { client: new Api({ token }, fetchImpl as unknown as typeof fetch), fetchImpl, token };
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("Api", () => {
  it("sends the users access token as a bearer token, same origin, without cookies or referrer", async () => {
    const { client, fetchImpl } = api(() => json({ ok: 1 }));
    expect(await client.get("/api/me")).toEqual({ ok: 1 });
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/me");
    expect(init).toMatchObject({ method: "GET", credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer" });
    expect((init.headers as Record<string, string>)["Authorization"]).toBe("Bearer USER-TOKEN");
  });

  it("uses the explicit step-up token for a signing call and the cached one for everything else", async () => {
    const { client, fetchImpl, token } = api(() => json({ token_id: "t" }));
    await client.post("/api/presentations/PRS-1/gates/G2/sign", { gate_id: "g", decision: "approve" }, "STEP-UP-TOKEN");
    const headers = (fetchImpl.mock.calls[0] as unknown as [string, RequestInit])[1].headers as Record<string, string>;
    expect(headers["Authorization"]).toBe("Bearer STEP-UP-TOKEN");
    expect(token).not.toHaveBeenCalled();
    await client.post("/api/presentations", {});
    expect(token).toHaveBeenCalledTimes(1);
  });

  it("never puts an identity in a signing body", async () => {
    const { client, fetchImpl } = api(() => json({}));
    await client.post("/api/presentations/PRS-1/gates/G3/sign", { gate_id: "g", decision: "release" }, "T");
    const body = (fetchImpl.mock.calls[0] as unknown as [string, RequestInit])[1].body as string;
    expect(Object.keys(JSON.parse(body))).toEqual(["gate_id", "decision"]);
  });

  it("turns an error answer into an ApiError with the fixed code, and keeps extra fields", async () => {
    const { client } = api(() => json({ error: "EVENT_NOT_RAISED", token_id: "abc", detail: "UPSTREAM_UNAVAILABLE" }, 502));
    const error = await client.post("/x", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 502, code: "EVENT_NOT_RAISED", detail: "UPSTREAM_UNAVAILABLE", extra: { token_id: "abc" } });
  });

  it("handles a non-JSON error body and a network failure", async () => {
    const { client } = api(() => new Response("<html>boom</html>", { status: 500 }));
    await expect(client.get("/x")).rejects.toMatchObject({ status: 500, code: "ERROR" });
    const failing = new Api({ token: async () => "t" }, (async () => { throw new TypeError("network"); }) as unknown as typeof fetch);
    await expect(failing.get("/x")).rejects.toMatchObject({ status: 0, code: "NETWORK" });
  });

  it("uploads the file as the raw body with its content type", async () => {
    const { client, fetchImpl } = api(() => json({ created: true }, 201));
    const file = new Blob(["%PDF-1"], { type: "application/pdf" });
    await client.upload("/api/presentations/PRS-1/documents?declared_type=invoice", file, "application/pdf");
    const [, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.body).toBe(file);
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/pdf");
  });

  it("fetches a page image as a blob with the bearer token", async () => {
    const { client } = api(() => new Response("png", { status: 200, headers: { "Content-Type": "image/png" } }));
    expect((await client.blob("/img")).size).toBe(3);
  });
});

describe("messages", () => {
  it("explains the signing refusals in words and shows an unknown code as the code", () => {
    for (const code of ["STALE_AUTH", "SELF_APPROVAL", "PRIOR_SIGNER", "SAME_PERSON_G2_G3", "NO_OPEN_GATE", "GATE_CHANGED", "REVIEW_INCOMPLETE", "KS_UNCONFIRMED", "KS_WRITE_FAILED", "KS_READ_FAILED", "KS_NOT_CONFIGURED"]) expect(MESSAGES[code]).toBeTruthy();
    expect(describeError(new ApiError(403, "SELF_APPROVAL"))).toMatch(/maker-checker/);
    expect(describeError(new ApiError(409, "SOMETHING_NEW"))).toBe("SOMETHING_NEW");
    expect(describeError(new ApiError(409, "SOMETHING_NEW", "short"))).toBe("SOMETHING_NEW: short");
    expect(describeError(new Error("x"))).toBe("x");
  });
});
