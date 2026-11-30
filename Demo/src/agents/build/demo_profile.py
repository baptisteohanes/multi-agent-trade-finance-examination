"""Demo profile: every adaptation of the LLD agent deployment pack for the CS22 demo, in one reviewable place.

`build/agents_source.py`, `build/tools_source.py`, `shared/preamble.md`, five of six agent instruction files and 14 of 15 skills are
byte-identical copies of the pack (see `pack_baseline.json`, which `build.py` enforces). What differs lives here and in `build.py`.
Rule: values that are only known at deploy time are placeholders that the deploy tooling replaces; nothing here is a secret.
"""

# ---------------------------------------------------------------- deploy-time placeholders (substituted by Bicep `replace()` or the deploy script)
APIM_HOST_PLACEHOLDER = "https://apim-gateway.invalid"       # replaced by azd env APIM_GATEWAY_URL (agent.yaml server_url)
ADAPTERS_URL_PLACEHOLDER = "https://mcp-adapters.invalid"    # replaced by the mcp-adapters external URL (OpenAPI servers[0].url)
FOUNDRY_ACCOUNT_PLACEHOLDER = "<foundry-account-name>"       # azd env FOUNDRY_ACCOUNT_NAME
RAI_ID_TEMPLATE = ("/subscriptions/${AZURE_SUBSCRIPTION_ID}/resourceGroups/${AZURE_RESOURCE_GROUP}/providers/"
                   "Microsoft.CognitiveServices/accounts/${FOUNDRY_ACCOUNT_NAME}/raiPolicies/{name}")

# ---------------------------------------------------------------- identity and names
TOOLS_APP_NAME = "tf-agent-tools-demo"
TOOLS_AUDIENCE = "api://tf-agent-tools-demo"                 # App ID URI: the Foundry connection `audience`. The APIM named value tf-tools-audience is the CLIENT ID (interfaces §2, §13).
# The demo's API Management service carries the user-assigned identity `id-apim`, so the policy must name it. Parameterised, otherwise unchanged.
APIM_MI_CLIENT_ID_NAMED_VALUE = "tf-apim-client-id"          # value = client ID of id-apim (Bicep). Set to None to emit the pack policy byte for byte.
# Demo deviation D-GS3-06 (DESIGN-NOTES.md A17): Entra mints the tools token for the project managed identity in v1 form (aud = App ID URI,
# iss = https://sts.windows.net/<tid>/) on some calls and in v2 form (aud = client ID, iss = https://login.microsoftonline.com/<tid>/v2.0)
# on others (gate GS attempt 3: intermittent APIM 401 "Audience is not valid"). The policy therefore accepts both audiences, pins the
# tenant and both issuer forms, and traces the aud, ver and iss claims of a refused token (never the token). Value of this named value =
# App ID URI of tf-agent-tools-demo (Bicep, apim.bicep). Set to None to drop the adaptation (A8 alone then applies).
TOOLS_AUDIENCE_URI_NAMED_VALUE = "tf-tools-audience-uri"
# The only claims a refusal trace may read from a token (D-GS3-06; log hygiene: never the token, never another claim).
REFUSAL_TRACE_CLAIMS = ("aud", "ver", "iss")
RAI_API_VERSION = "2025-06-01"                               # the API version Demo/infra uses for raiPolicies and raiBlocklists
# P13 review L2 (DESIGN-NOTES.md A18): the pack policy says "Gap: API Management acceptance of agent tokens is unproven; phase-0 test (HLD 10.3)". Gate GS attempt 3 closed that gap
# (APIM accepted the generated policies: agent A 200, agent C 403, see cs22-demo-gs-report-3.md), so the comment is replaced. Comment text only; no policy element changes.
# Set GAP_COMMENT_CLOSED to None to emit the pack comment byte for byte.
PACK_GAP_COMMENT = "             Gap: API Management acceptance of agent tokens is unproven; phase-0 test (HLD 10.3). -->\n"
GAP_COMMENT_CLOSED = "             Gap closed in the demo: gate GS attempt 3 proved that API Management accepts these agent tokens (agent A 200, agent C 403). -->\n"

# DESIGN-NOTES.md A33: demo THROUGHPUT setting (not a security setting). The pack's per-agent `rate-limit-by-key` allows 300 calls per 60 s, keyed per agent (all conversations
# of an agent share one counter). Project decision 2026-11-28: the evaluation run keeps runner/step concurrency 4 and the limit is raised instead. Measured in run 5
# (cs22-demo-gpt6sol-run5-diagnosis.md): four parallel tf-extraction conversations made 300-313 calls/min, so API Management answered 429, Foundry surfaced it as
# tool_user_error and the step failed (AGENT_STEP_FAILED). Only the `calls` attribute of the MCP policies changes (renewal period, counter key and the
# per-agent daily quota-by-key stay as in the pack). Set to None to emit the pack value (300) byte for byte.
# A34 (project decision 2026-11-28 23:10, fallback to GPT-5.1): the value is None again, so the policies carry the pack's 300 and A33 is INACTIVE; the mechanism stays for a later run.
APIM_MCP_RATE_LIMIT_CALLS_PER_MINUTE = None

# ---------------------------------------------------------------- model profile (architecture §12.5; council K3)
DEPLOYMENT_PROFILE = "demo-global"
DEPLOYMENT_SKU = "GlobalStandard"
# DESIGN-NOTES.md A34 (project decision 2026-11-28 23:10): every agent runs on GPT-5.1 (version 2025-11-13, Global Standard) again. A26 (switch to GPT-6-sol), A32 (examination effort
# "high") and A33 (APIM rate limit 900) are ROLLED BACK; the instruction and code changes A27 to A31 stay. `build.py` takes the model, version and deployment of every agent from the
# constants below (the pack's `agents_source.py` names the same GPT-5.1 deployments, so the values equal the pack's).
# One deployment per quota: `gpt-51-general` (five agents) and `gpt-51-exam` (tf-examination); the same names are in Demo/infra (modelDeployments).
MODEL_NAME = "gpt-5.1"
MODEL_VERSION = "2025-11-13"
DEPLOYMENT_GENERAL = "gpt-51-general"
DEPLOYMENT_EXAM = "gpt-51-exam"
AGENT_DEPLOYMENT = {
    "tf-extraction": DEPLOYMENT_GENERAL, "tf-examination": DEPLOYMENT_EXAM, "tf-sharia": DEPLOYMENT_GENERAL,
    "tf-screening": DEPLOYMENT_GENERAL, "tf-release": DEPLOYMENT_GENERAL, "tf-supervisor": DEPLOYMENT_GENERAL,
}
# `temperature` is removed for every agent (the Responses API reasoning models do not take it); `reasoning_effort` is kept.
# Extraction and the read-only agents use low effort; examination and Sharia reasoning use medium (K3: low or medium).
# `max_output_tokens` counts reasoning tokens and tool-call arguments too. The caps are the A25 values, measured on 2026-11-27 on the deployed GPT-5.1 agents
# (322 healthy calls; rule: cap = max(healthy max x 1.5, p99 x 2), rounded up to the next 1,000; zero healthy calls cut; see DESIGN-NOTES.md A25) and restored by A34 after the
# GPT-6-sol period (A26 dropped them, A31 re-measured them on GPT-6-sol; both rolled back). tf-supervisor keeps 4000 (only 5 samples). Foundry enforces a cap sent per request, not the
# cap in the agent definition on `agent_reference` calls, so the workflow sends these values with every Responses call (registry.json, `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` true);
# the definition value only keeps the manifest consistent. The runaway volume bound of a stream (4 x cap x 4 characters) and the `output_cap_reached` flag use the same cap.
AGENT_SETTINGS = {
    "tf-extraction":  {"reasoning_effort": "low",    "max_output_tokens": 34000},
    "tf-examination": {"reasoning_effort": "medium", "max_output_tokens": 36000},
    "tf-sharia":      {"reasoning_effort": "medium", "max_output_tokens": 29000},
    "tf-screening":   {"reasoning_effort": "low",    "max_output_tokens": 12000},
    "tf-release":     {"reasoning_effort": "low",    "max_output_tokens": 4000},
    "tf-supervisor":  {"reasoning_effort": "low",    "max_output_tokens": 4000},
}
ALLOWED_REASONING_EFFORT = ("low", "medium")
MAX_OUTPUT_TOKENS_BOUNDS = (1000, 36000)

# Council S8: the untrusted-content skill is in every agent's instructions. The pack left it out of the supervisor.
SKILLS_PREPEND = {"tf-supervisor": ["tf-untrusted-content"]}
REQUIRED_SKILL_EVERY_AGENT = "tf-untrusted-content"

# ---------------------------------------------------------------- tool catalogue: backends of the demo (interfaces §9, Details §7)
BACKENDS = {
    "get_presentation_documents": "docs-service (intake registration store)",
    "get_layout_result": "docs-service (Document Intelligence prebuilt-layout through the Foundry AI Services account; layout cache in Blob)",
    "save_extraction_result": "docs-service (extraction store; validates against the field catalogue)",
    "get_credit_terms": "sim-trade-finance (letter-of-credit master and amendments)",
    "get_extracted_fields": "docs-service (extraction store)",
    "search_rulebook": "mcp-adapters rulebook module (SQL full-text over the rulebook paraphrase corpus)",
    "check_citations": "mcp-adapters citation checker (deterministic)",
    "get_transaction_events": "sim-trade-finance (Murabaha events)",
    "get_contract_terms": "sim-trade-finance (Murabaha contract)",
    "check_murabaha_sequence": "mcp-adapters sequence rules (rules as data, deterministic)",
    "search_sharia_corpus": "mcp-adapters rulebook module (SQL full-text over the Sharia paraphrase corpus)",
    "get_goods_classification": "sim-screening (goods classification)",
    "read_reference_data": "sim-screening (reference data)",
    "classify_goods": "sim-screening (goods classification)",
    "submit_screening": "sim-screening (screening engine and TBML rules)",
    "place_hold": "sim-core-banking (hold API)",
    "raise_aml_alert": "sim-core-banking (AML case management, write-only)",
    "get_approved_case": "sim-trade-finance (approved-case view; reads apr and cbs)",
    "get_sharia_fees": "sim-trade-finance (fee service)",
    "submit_payment_instruction": "sim-payment-hub",
    "get_case_state": "mcp-adapters case-state module (wf, apr, dir)",
}

# Two model-facing tool descriptions state facts that are not true in the demo. Exactly one occurrence of each `old` must exist.
DESCRIPTION_REPLACEMENTS = {
    "get_presentation_documents": [("in the accelerator these flags are stubs, declared in the README limitations)",
                                    "in the demo the malware flag is a real ClamAV scan and the Prompt Shields flag is a real Azure AI Content Safety check of the extracted text)")],
    "read_reference_data": [("reference data held in the UAE:", "reference data held in the platform's simulated screening system:")],
    "get_approved_case": [("production tokens use ES256 on a Managed HSM key, the accelerator signs Ed25519 locally;",
                           "tokens are signed ES256 with a software-protected key in Key Vault;")],
    # D-P14R-04: wording trimmed (meaning kept) so that the A19 element text fits APIM's 1000-character limit for an MCP tool description.
    "submit_screening": [("or read an earlier run by passing its run_id with empty entity lists.", "or read an earlier run by its run_id with empty lists."),
                         ("matching settings and thresholds ids, the engine result per entity, the rule-set version and its flags, and country-risk routing.",
                          "settings and threshold ids, the result per entity, rule-set version and flags, country-risk routing."),
                         ("The screening engine is the only matching authority: if it is unavailable the run returns pending and nothing is cleared; you propose normalisation and advice only.",
                          "The engine is the only matching authority: if unavailable the run is pending and nothing is cleared; you propose normalisation and advice only.")],
}

# A19 (RC-1, P14-T04 diagnosis): every tool whose input has an array parameter gets a one-line copy of that parameter's element type appended to its
# model-facing description. The live extraction agent saw `fields` as `never[]` through Foundry's MCP client and saved 0 fields in 102 of 102 calls, although
# the REST contract, APIM's stored component and APIM's `tools/list` carry the full element schema. A description reaches the model on every path; the schema
# itself is unchanged and the server-side validation is identical. Set to None to emit the pack descriptions.
SCHEMA_DIGEST_INTRO = "Array elements (property without a type = string; all required unless marked `?`; no extras): "

# D-P14R-04: limits of the APIM MCP tool resource (Microsoft.ApiManagement/service/apis/tools): description <= 1000 characters, name 1-80 of letters, digits, `_`, `-`.
# A tool that breaks one fails the whole APIM deployment, and the server re-import has already cleared its tools. build.py fails on a tool above either limit.
APIM_MCP_TOOL_DESCRIPTION_MAX = 1000
APIM_MCP_TOOL_NAME_MAX = 80
# A21 (iteration 249): a property description of a tool input is at most this long (the limits themselves are written into it by tools_source.py's helpers).
PROPERTY_DESCRIPTION_MAX = 1000

# ---------------------------------------------------------------- containment (council S8)
ALLOWED_TOOL_KEYS = ("type", "server_label", "server_url", "project_connection_id", "allowed_tools", "require_approval")
FORBIDDEN_TOOL_MARKERS = ("web_search", "bing", "code_interpreter", "file_search", "computer_use", "openapi", "azure_function",
                          "azure_ai_search", "fabric", "sharepoint", "a2a", "image_generation", "function")
