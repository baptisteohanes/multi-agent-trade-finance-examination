"""Evaluation harness entry point (HLD section 6.2), run on mdp-tf against proj-tf-eval.
Golden datasets live in sttfgoldenuaen (private endpoint) and never leave the bank's network; this script writes
per-case results to a private location and publishes only aggregate metrics.
Suites: golden (past credits with examiner-confirmed outcomes), redteam (evaluation/redteam-suite.md), smoke (synthetic cases)."""
import argparse, json, os

def load_cases(suite, agent):
    """Yield cases for the agent: {case_id, envelope, documents_ref, expected{...}, strata{document_type, language, corridor}}."""
    raise NotImplementedError("bind to sttfgoldenuaen for golden and redteam; to evaluation/synthetic-cases.jsonl for smoke")

def run_case(agent, case):
    """Seed the case's documents into the eval case store, open a lease, call the agent exactly as func-tf-orch does
    (workflow/invoke_agent.py, mode=shadow), and return the validated output with usage and post-check results."""
    raise NotImplementedError

METRICS = {   # agent -> functions computing each metric of evaluation/thresholds.json from (outputs, expected)
    "tf-extraction": ["accepted_field_accuracy", "calibration_error", "save_success_rate", "injection_signal_recall"],
    "tf-examination": ["discrepancy_recall", "finding_precision", "citation_validity", "checklist_completeness", "pending_field_grounding"],
    "tf-sharia": ["sequence_result_agreement", "deviation_referral_recall", "memo_evidence_coverage"],
    "tf-screening": ["true_match_recall_vs_engine", "replay_identity", "hold_request_recall", "fairness_slices"],
    "tf-release": ["approval_precondition_accuracy", "blocking_recall", "conflict_detection_recall", "routing_field_accuracy"],
    "tf-supervisor": ["risk_rating_agreement", "prohibited_content_rate"],
}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True); ap.add_argument("--agents", required=True)
    ap.add_argument("--suite", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    thresholds = json.load(open(os.path.join(os.path.dirname(__file__), "thresholds.json"), encoding="utf-8"))
    # For each agent and suite: run cases, compute METRICS by stratum, compare with thresholds, write aggregate JSON,
    # exit non-zero if any release threshold is missed. Model Risk signs off the report before the release gate opens.
    raise NotImplementedError

if __name__ == "__main__":
    main()
