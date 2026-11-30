// azd parameters for main.bicep (resource-table §5). Values come from the azd environment (.azure/<env>/.env):
// azd sets AZURE_ENV_NAME, AZURE_LOCATION, AZURE_PRINCIPAL_ID and SERVICE_<NAME>_RESOURCE_EXISTS; the preprovision hook
// writes the ENTRA_* values and NOTIFY_EMAIL is set once by the operator (`azd env set NOTIFY_EMAIL <address>`).
// Every guardrail keeps its main.bicep default unless the operator sets the variable below (no secret is read here).
using 'main.bicep'

param environmentName = readEnvironmentVariable('AZURE_ENV_NAME', 'dev')
param location = readEnvironmentVariable('AZURE_LOCATION', 'swedencentral')
param principalId = readEnvironmentVariable('AZURE_PRINCIPAL_ID', '')
param principalType = readEnvironmentVariable('AZURE_PRINCIPAL_TYPE', 'User')
param notifyEmail = readEnvironmentVariable('NOTIFY_EMAIL') // required (D8): azd env set NOTIFY_EMAIL <address>

// Entra objects (created by Demo/scripts/entra through the preprovision hook; never by Bicep). Required: no default,
// so a provision without the preprovision hook fails at parameter compilation instead of deploying open Easy Auth.
param entraWorkbenchClientId = readEnvironmentVariable('ENTRA_WORKBENCH_CLIENT_ID')
param entraWorkbenchAppIdUri = readEnvironmentVariable('ENTRA_WORKBENCH_APP_ID_URI', '')
param entraPlatformClientId = readEnvironmentVariable('ENTRA_PLATFORM_CLIENT_ID')
param entraPlatformAppIdUri = readEnvironmentVariable('ENTRA_PLATFORM_APP_ID_URI')
param entraToolsClientId = readEnvironmentVariable('ENTRA_TOOLS_CLIENT_ID')
// App ID URI of tf-agent-tools-demo -> APIM named value tf-tools-audience-uri (v1 token aud; DEV-039). Required like the client ID.
param entraToolsAppIdUri = readEnvironmentVariable('ENTRA_TOOLS_APP_ID_URI')
// toolsTokenAudience keeps its main.bicep default (= entraToolsClientId; interfaces §2, §13): never the App ID URI.

// API Management. apimSku/apimCapacity keep Developer/1 (ADR-004). APIM_KILLSWITCH_READY is computed by the
// preprovision hook ("true" only when all six tf-ks-* named values exist); false deploys fail-closed bootstrap policies
// that the postprovision hook then arms (modules/apim/apim-mcp-policies.bicep).
param apimKillSwitchReady = bool(readEnvironmentVariable('APIM_KILLSWITCH_READY', 'false'))

// Demo window and capacity switches (operator)
param demoWarm = bool(readEnvironmentVariable('DEMO_WARM', 'false'))
// Model capacity in thousands of TPM per GlobalStandard deployment: gpt-51-general default 500 (DEV-006:
// extraction 429s at 250), gpt-51-exam default 250 (DEV-037); quota limit 1000 in swedencentral, so a
// fresh estate needs 750 unused. With less quota, `azd env set MODEL_CAPACITY_GENERAL <n>` (1 to 1000; 250 was the old
// default) / MODEL_CAPACITY_EXAM (1 to 250). Global Standard is pay per token: capacity is a rate ceiling, not a charge.
// NOTE: an azd environment that already holds MODEL_CAPACITY_GENERAL (for example `skel`, which the skeleton harness sets
// on every run) keeps that value until it is changed or removed.
// DEV-007: the CS22 `demo` environment sets MODEL_CAPACITY_GENERAL=750 (whole regional limit with exam 250).
// DEV-095 (project decision 2026-11-28 23:10): GPT-5.1 again after the GPT-6-sol trial (DEV-094), same values. The model and
// deployment names are NOT azd keys: they are main.bicep parameters (modelGeneral, modelExam), reviewed in the repo
// together with the agent definitions that reference them.
param modelCapacityGeneral = int(readEnvironmentVariable('MODEL_CAPACITY_GENERAL', '500'))
param modelCapacityExam = int(readEnvironmentVariable('MODEL_CAPACITY_EXAM', '250'))
// Workflow bounds (optional; `azd env set TF_G4_MAX_REOPENS <0..10>` / TF_MANUAL_RESUME_MAX <1..10>; default 3 each).
param workflowG4MaxReopens = int(readEnvironmentVariable('TF_G4_MAX_REOPENS', '3'))
param workflowManualResumeMax = int(readEnvironmentVariable('TF_MANUAL_RESUME_MAX', '3'))
// 429 budget of an agent step in seconds (DEV-006; optional `azd env set TF_AGENT_STEP_RATE_LIMIT_BUDGET_S <30..900>`;
// default 600, code default 180). Becomes the Function app setting of the same name; a change restarts the Function app.
param workflowAgentStepRateLimitBudgetS = int(readEnvironmentVariable('TF_AGENT_STEP_RATE_LIMIT_BUDGET_S', '600'))
// Concurrency cap of agent steps per model deployment (DEV-116, project decision 2026-11-28; optional
// `azd env set TF_AGENT_STEP_MAX_CONCURRENCY <0..20>`, 0 = no cap; default 2 = code default) and the longest a step waits
// for a slot in seconds (optional `azd env set TF_AGENT_STEP_SLOT_WAIT_S <0..900>`; default 180 = code default). The CS22
// evaluation runs at 4 per deployment. Each becomes the Function app setting of the same name; a change restarts the Function app.
param workflowAgentStepMaxConcurrency = int(readEnvironmentVariable('TF_AGENT_STEP_MAX_CONCURRENCY', '2'))
param workflowAgentStepSlotWaitS = int(readEnvironmentVariable('TF_AGENT_STEP_SLOT_WAIT_S', '180'))
// Per-request output cap of the agent calls (DEV-094; optional `azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS
// false|true`; default true = SC-10). Becomes the Function app setting of the same name; a change restarts the Function app.
// DEV-095 (GPT-5.1 fallback): MUST be true on GPT-5.1 (A25: the measured caps are sent per request). The CS22 `demo`
// environment held false for the GPT-6-sol trial: `azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS true` before the provision.
param workflowSendMaxOutputTokens = bool(readEnvironmentVariable('TF_AGENT_SEND_MAX_OUTPUT_TOKENS', 'true'))
// Worker threads of the workflow Function app (DEV-007; optional `azd env set WORKFLOW_PYTHON_THREADS <1..32>`; default 16).
// Becomes PYTHON_THREADPOOL_THREAD_COUNT; the azd key differs on purpose so a local Python variable of that name is never picked up.
param workflowPythonThreadCount = int(readEnvironmentVariable('WORKFLOW_PYTHON_THREADS', '16'))

// Contingencies (ADR-006; both false unless a project decision changes them)
param natGateway = bool(readEnvironmentVariable('NAT_GATEWAY', 'false'))
param foundryPrivateEndpoint = bool(readEnvironmentVariable('FOUNDRY_PRIVATE_ENDPOINT', 'false'))

// azd "exists or latest image" pattern (azd sets SERVICE_<NAME>_RESOURCE_EXISTS; the hook sets OPS_RUNNER_EXISTS)
param workbenchExists = bool(readEnvironmentVariable('SERVICE_WORKBENCH_RESOURCE_EXISTS', 'false'))
param approvalServiceExists = bool(readEnvironmentVariable('SERVICE_APPROVAL_SERVICE_RESOURCE_EXISTS', 'false'))
param docsServiceExists = bool(readEnvironmentVariable('SERVICE_DOCS_SERVICE_RESOURCE_EXISTS', 'false'))
param mcpAdaptersExists = bool(readEnvironmentVariable('SERVICE_MCP_ADAPTERS_RESOURCE_EXISTS', 'false'))
param simTradeFinanceExists = bool(readEnvironmentVariable('SERVICE_SIM_TRADE_FINANCE_RESOURCE_EXISTS', 'false'))
param simCoreBankingExists = bool(readEnvironmentVariable('SERVICE_SIM_CORE_BANKING_RESOURCE_EXISTS', 'false'))
param simScreeningExists = bool(readEnvironmentVariable('SERVICE_SIM_SCREENING_RESOURCE_EXISTS', 'false'))
param simPaymentHubExists = bool(readEnvironmentVariable('SERVICE_SIM_PAYMENT_HUB_RESOURCE_EXISTS', 'false'))
param opsRunnerExists = bool(readEnvironmentVariable('OPS_RUNNER_EXISTS', 'false'))
// DEV-065: no ClamAV parameter. The sidecar digest is pinned in clamav-image.json (read by Bicep and by the preprovision
// hook that imports it into ACR); CLAMAV_IMAGE_DIGEST in the azd environment is informational only.

// DEV-062: per-estate salt of the Foundry account name (aif-cs22demo-<env>-<salt>). Written by the preprovision hook when
// absent (6 lower-case letters or digits, crypto-random), cleared by postdown after a full teardown.
// DEV-067: empty default, so this file compiles when the salt is absent or cleared; `azd down` compiles it
// to find the deployment and failed with BCP427 before (postdown never ran). Provision stays safe: main.bicep
// foundryNameSaltChecked fails the ARM preflight with a clear message when the salt is empty or malformed, so a provision
// without the hook never creates an unsalted account (and never reuses a purged account name).
param foundryNameSalt = readEnvironmentVariable('FOUNDRY_NAME_SALT', '')
