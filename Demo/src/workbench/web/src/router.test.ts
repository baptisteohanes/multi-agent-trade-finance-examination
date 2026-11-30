import { describe, expect, it } from "vitest";
import { MAX_UPLOAD_BYTES, checkFile } from "./pages/Intake";
import { localHash, parseRoute } from "./router";

describe("upload pre-check (the server enforces the same rules again before the malware scan)", () => {
  it("accepts PDF, PNG, JPEG and TIFF", () => {
    expect(checkFile({ name: "a.pdf", type: "application/pdf", size: 10 })).toEqual({ contentType: "application/pdf" });
    expect(checkFile({ name: "a.PNG", type: "image/png", size: 10 })).toEqual({ contentType: "image/png" });
    expect(checkFile({ name: "a.jpg", type: "image/jpeg", size: 10 })).toEqual({ contentType: "image/jpeg" });
    expect(checkFile({ name: "a.jpeg", type: "", size: 10 })).toEqual({ contentType: "image/jpeg" });
    expect(checkFile({ name: "a.tif", type: "image/tiff", size: 10 })).toEqual({ contentType: "image/tiff" });
    expect(checkFile({ name: "a.tiff", type: "", size: 10 })).toEqual({ contentType: "image/tiff" });
  });
  it("refuses other types, empty files and files over the cap", () => {
    expect(checkFile({ name: "a.exe", type: "application/x-msdownload", size: 10 })).toEqual({ error: "UNSUPPORTED_TYPE" });
    expect(checkFile({ name: "a.html", type: "text/html", size: 10 })).toEqual({ error: "UNSUPPORTED_TYPE" });
    expect(checkFile({ name: "a.pdf", type: "text/plain", size: 10 })).toEqual({ error: "UNSUPPORTED_TYPE" });
    expect(checkFile({ name: "noextension", type: "", size: 10 })).toEqual({ error: "UNSUPPORTED_TYPE" });
    expect(checkFile({ name: "a.pdf", type: "application/pdf", size: 0 })).toEqual({ error: "EMPTY_FILE" });
    expect(checkFile({ name: "a.pdf", type: "application/pdf", size: MAX_UPLOAD_BYTES + 1 })).toEqual({ error: "TOO_LARGE" });
    expect(checkFile({ name: "a.pdf", type: "application/pdf", size: MAX_UPLOAD_BYTES })).toEqual({ contentType: "application/pdf" });
  });
});

describe("router", () => {
  it("parses the pages and their parameters", () => {
    expect(parseRoute("")).toEqual({ name: "cases", params: {} });
    expect(parseRoute("#/")).toEqual({ name: "cases", params: {} });
    expect(parseRoute("#/cases/PRS-1")).toEqual({ name: "case", params: { ref: "PRS-1" } });
    expect(parseRoute("#/intake")).toEqual({ name: "intake", params: {} });
    expect(parseRoute("#/intake/PRS-1")).toEqual({ name: "intake", params: { ref: "PRS-1" } });
    expect(parseRoute("#/gate/PRS-1/G3")).toEqual({ name: "gate", params: { ref: "PRS-1", gate: "G3" } });
    expect(parseRoute("#/gate/PRS-1/HSA")).toEqual({ name: "gate", params: { ref: "PRS-1", gate: "HSA" } });
    expect(parseRoute("#/console/scr")).toEqual({ name: "console", params: { service: "scr" } });
    expect(parseRoute("#/replay/SYS-KILLSWITCH")).toEqual({ name: "replay", params: { ref: "SYS-KILLSWITCH" } });
  });
  it("does not match malformed or hostile hashes", () => {
    for (const h of ["#/gate/PRS-1/G9", "#/console/evil", "#/cases/a b", "#/cases/../x", "#/review/" + "x".repeat(40), "#/unknown"]) expect(parseRoute(h).name).toBe("notfound");
  });
  it("accepts a notice deep link that stays inside the app and nothing else", () => {
    expect(localHash("/#/cases/PRS-1")).toBe("#/cases/PRS-1");
    expect(localHash("#/gate/PRS-1/G2")).toBe("#/gate/PRS-1/G2");
    for (const bad of [null, "", "https://evil.example/#/cases/x", "//evil.example", "javascript:alert(1)", "/#/../../x?y"]) expect(localHash(bad)).toBeNull();
  });
});
