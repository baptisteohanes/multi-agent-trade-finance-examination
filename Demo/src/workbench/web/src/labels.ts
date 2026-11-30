import labels from "./labels.json";

/** Honest labelling (plan Details section 15, deviations register of the architecture documents). The text lives in labels.json; a test compares it with the register. */
export interface Deviation {
  n: number;
  label: string;
  dynamic?: string;
  closed?: boolean;
}

export const DISCLOSURES: readonly string[] = labels.disclosures;
export const DEVIATIONS: readonly Deviation[] = labels.deviations;

/** Item 11 shows the real signature date from the document service when it is known. */
export function deviationText(d: Deviation, signaturesAsOf: string | null | undefined): string {
  if (d.dynamic === "signatures") {
    return `Malware signatures as of ${signaturesAsOf ?? "the image build date (not reported by the scan service)"}.`;
  }
  return d.label;
}

/** Wording the UI must never use about itself: the demo is not validated, compliant, production-ready or safe. */
export const FORBIDDEN_CLAIMS = [/\bvalidated\b/i, /\bcompliant with\b/i, /\bproduction[- ]ready\b/i, /\bis safe\b/i, /\bcertified\b/i];
