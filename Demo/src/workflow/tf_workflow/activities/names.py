"""Activity names, shared by the orchestrator and the function registrations (one place, so a rename cannot desynchronise them)."""

ANALYSE_DOCUMENTS = "analyse_documents"
RUN_AGENT_STEP = "run_agent_step"                 # extraction: raises on a Foundry failure (Durable retries it); a model-deployment give-up (429 budget, no slot) is returned as manual_queue data instead (RC-2)
RUN_AGENT_STEP_GUARDED = "run_agent_step_guarded"  # fan-out steps: never raises; a final failure is data (one failed track must not hide the results of the others)
RECORD_TRANSITION = "record_transition"
SET_OVERLAY = "set_overlay"
RECORD_CLOCK_FIRED = "record_clock_fired"
DELETE_CONVERSATIONS = "delete_agent_conversations"
BUILD_ENVELOPE = "build_envelope"
CASE_FACTS = "case_facts"
OPEN_GATE = "open_gate"
SYNC_HOLDS = "sync_holds"
RELEASE_HOLD = "release_hold"
SUBMIT_REFUSAL = "submit_refusal"
EXPORT_REFUSAL = "export_refusal"
RECORD_ISSUANCE = "record_issuance"
RECORD_RELEASE = "record_release"
PAYMENT_STATE = "payment_state"
NOTIFY_CLOCK = "notify_clock"
SEAL = "seal"
CREATE_APPROVED_CASE = "create_approved_case"
REOPEN_G4 = "reopen_g4"                           # G4 fee quote ran out before the signature: fresh quote, new gate instance (the old one is cancelled)
RECORD_MANUAL_RESUME = "record_manual_resume"     # a manual_resume request was acted on (or refused): journal it and take the manual-queue overlay off when nothing else waits for a person
ORCHESTRATOR = "presentation_orchestrator"

# (activity name, method of WorkflowActivities): ``function_app.py`` registers every one of them
ACTIVITIES = (
    (ANALYSE_DOCUMENTS, "analyse_documents"), (RUN_AGENT_STEP, "run_agent_step"), (RUN_AGENT_STEP_GUARDED, "run_agent_step_guarded"), (RECORD_TRANSITION, "record_transition"),
    (SET_OVERLAY, "set_overlay"), (RECORD_CLOCK_FIRED, "record_clock_fired"), (DELETE_CONVERSATIONS, "delete_agent_conversations"), (BUILD_ENVELOPE, "build_envelope"),
    (CASE_FACTS, "case_facts"), (OPEN_GATE, "open_gate"), (SYNC_HOLDS, "sync_holds"), (RELEASE_HOLD, "release_hold"), (SUBMIT_REFUSAL, "submit_refusal"), (EXPORT_REFUSAL, "export_refusal"),
    (RECORD_ISSUANCE, "record_issuance"), (RECORD_RELEASE, "record_release"), (PAYMENT_STATE, "payment_state"), (NOTIFY_CLOCK, "notify_clock"), (SEAL, "seal"),
    (CREATE_APPROVED_CASE, "create_approved_case"), (REOPEN_G4, "reopen_g4"), (RECORD_MANUAL_RESUME, "record_manual_resume"),
)
