import { describe, expect, it } from "vitest";
import { DEVIATIONS, DISCLOSURES, FORBIDDEN_CLAIMS, deviationText } from "./labels";

describe("honesty labels", () => {
  it("lists all fifteen deviations in order, including the APIM Developer tier, the dormant opt-in item 12 and the earlier revision items 13 to 15", () => {
    expect(DEVIATIONS.map((d) => d.n)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]);
    expect(DEVIATIONS[4]?.label).toBe("API Management Developer tier: no SLA, not for production.");
    expect(DEVIATIONS[11]?.closed).toBeFalsy();
    expect(DEVIATIONS[11]?.label).toMatch(/Dormant opt-in, off by default.*-IncludeSmokeClient.*Conditional Access.*the default estate has none/);
    expect(DEVIATIONS[12]?.label).toMatch(/digest .* not a signature/);
    expect(DEVIATIONS[13]?.label).toMatch(/tenant administrator/);
    expect(DEVIATIONS[14]?.label).toMatch(/certificate service principal .* sandbox tenant/);
    expect(DEVIATIONS.filter((d) => d.closed).length).toBe(0);
    expect(DISCLOSURES).toContain("API Management Developer tier: no SLA, not for production.");
    expect(DISCLOSURES.some((d) => d.includes("not market rates"))).toBe(true);
    expect(DISCLOSURES.some((d) => d.includes("does not prove MFA"))).toBe(true);
    expect(DISCLOSURES.some((d) => d.includes("Prompt Shields checks document text"))).toBe(true);
  });

  it("shows the real signature date in item 11 when the scan service reports it", () => {
    const item = DEVIATIONS[10];
    expect(item && deviationText(item, "2026-11-20")).toBe("Malware signatures as of 2026-11-20.");
    expect(item && deviationText(item, null)).toMatch(/image build date/);
  });

  it("never claims the demo is validated, compliant, certified, safe or production-ready", () => {
    const all = [...DISCLOSURES, ...DEVIATIONS.map((d) => d.label)].join("\n");
    for (const claim of FORBIDDEN_CLAIMS) expect(all).not.toMatch(claim);
    expect(all).toMatch(/not for production/);
  });
});
