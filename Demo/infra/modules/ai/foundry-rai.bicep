// Foundry guardrails, part 2 of 2 (resource-table rows 23 and 24): the two RAI policies and the two model
// deployments that use them (raw: row 24 is a portfolio gap, row 23 is raw for the order, deviation DEV-100).
// Called by foundry.bicep as `foundry-rai`.
//
// DEV-049 (an earlier revision shape (a)): `rai-tf-strict-outbound` lists the custom blocklist
// `bl-tipping-off` in `customBlocklists`. Once an earlier revision made the foundry inputs deterministic, ARM preflight
// validated that policy against an empty estate and the Cognitive Services RP refused it ("Resource has invalid
// blocklist reference"). This module therefore receives `blocklistName` from the OUTPUT of `foundry-blocklist`
// (a runtime value), and the implicit dependency orders the policies after the blocklist.
// The two ARM engines treat that output differently (DEV-053/DEV-054, an earlier revision-208, proven live):
//   * `az deployment sub validate` at the default Provider level (the preflight `azd provision` runs) cannot
//     evaluate the parameter, so it defers this module to deployment time: Succeeded on an empty estate. This is
//     the Gate A preflight gate.
//   * `az deployment sub what-if` PREDICTS the output from the template (`name` is template-known), so it evaluates
//     this module; at the Provider level it then preflights the outbound policy against an account without the
//     blocklist and fails on an empty estate. The harness what-if therefore runs with `--validation-level Template`,
//     which previews every resource here (both policies, both deployments) and the blocklist.
// Do not replace the parameter with a literal or a compile-time expression: validate (and azd provision) would fail
// again on a fresh estate. Check both engines: Demo/infra/tests/Test-ArmValidate.ps1 (validate) and the same script
// with -WhatIf (Template-level what-if).
// Resource names, API versions and properties are unchanged from the former inline declarations in foundry.bicep.
targetScope = 'resourceGroup'

@description('Foundry (AIServices) account name; the account and its projects are created by the caller before this module.')
param accountName string

@description('Name of the custom blocklist the pack\'s policies reference. MUST be the output of foundry-blocklist (runtime value; see the header).')
param blocklistName string

// DEV-094 (project decision): the model of each deployment is a parameter (deployment name, model, version),
// so a future model swap is a parameter change in main.bicep. A new model takes NEW deployment names (the agents then
// switch to them); a deployment's model is never changed in place under the same name. DEV-095 (project decision 2026-11-28
// 23:10): main.bicep defaults are GPT-5.1 again (gpt-51-general / gpt-51-exam, gpt-5.1 2025-11-13) after the GPT-6-sol trial.
@export()
@description('One GlobalStandard model deployment: the deployment name the agents reference, and the OpenAI model name and version (D7).')
type modelDeploymentSpec = {
  @description('Deployment name (what the agent definitions reference), for example gpt-51-general.')
  @minLength(2)
  @maxLength(64)
  deploymentName: string

  @description('OpenAI model name in the regional catalogue, for example gpt-5.1.')
  @minLength(1)
  name: string

  @description('Pinned model version, for example 2025-11-13 (NoAutoUpgrade).')
  @minLength(1)
  version: string
}

@description('Deployment of the general agents (extraction, Sharia, screening, release, supervisor) with policy rai-tf-strict (DEV-094).')
param modelGeneral modelDeploymentSpec

@description('Deployment of the examination agent with policy rai-tf-strict-outbound (DEV-094).')
param modelExam modelDeploymentSpec

@description('GlobalStandard capacity of the general deployment in thousands of TPM (MODEL_CAPACITY_GENERAL; set in main.bicep).')
@minValue(1)
@maxValue(1000)
param modelCapacityGeneral int

@description('GlobalStandard capacity of the examination deployment in thousands of TPM (MODEL_CAPACITY_EXAM).')
@minValue(1)
@maxValue(250)
param modelCapacityExam int

@description('Keep the pack\'s Indirect Attack filter with source PostToolCall (row 24: remove only if the RP rejects it).')
param raiPostToolCallFilter bool

resource ai 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: accountName
}

// ---------------------------------------------------------------- RAI policies (row 24)
// Guardrail JSON copied unmodified from the agent deployment pack (hashes in ../../DESIGN-NOTES.md); only `properties` is read.
var strictSource = loadJsonContent('guardrails/rai-tf-strict.json')
var outboundSource = loadJsonContent('guardrails/rai-tf-strict-outbound.json')

var policies = [
  {
    name: 'rai-tf-strict'
    source: strictSource.properties
  }
  {
    name: 'rai-tf-strict-outbound'
    source: outboundSource.properties
  }
]

// The estate declares exactly one custom blocklist (foundry-blocklist), the one every pack policy references
// (`bl-tipping-off`); each `customBlocklists` entry keeps its `blocking` and `source` and takes the blocklist name from
// the module input, so the deployed value is identical to the pack file.
@batchSize(1)
resource raiPolicies 'Microsoft.CognitiveServices/accounts/raiPolicies@2025-06-01' = [
  for p in policies: {
    parent: ai
    name: p.name
    properties: {
      basePolicyName: p.source.basePolicyName
      contentFilters: filter(p.source.contentFilters, f => raiPostToolCallFilter || f.source != 'PostToolCall')
      customBlocklists: map(p.source.?customBlocklists ?? [], b => union(b, { blocklistName: blocklistName }))
    }
  }
]

// ---------------------------------------------------------------- model deployments (row 23); serial: the account accepts one deployment operation at a time
// D7: GPT-5.1 (gpt-5.1 2025-11-13), restored by DEV-095 after the GPT-6-sol trial of DEV-094. Two distinct names are
// required: one name for both would make the second loop item overwrite the first with the other RAI policy.
var generalDeploymentName = modelGeneral.deploymentName != modelExam.deploymentName
  ? modelGeneral.deploymentName
  : fail('DEV-094 guard: modelGeneral.deploymentName and modelExam.deploymentName must differ (one RAI policy per deployment). Nothing was deployed')

var deployments = [
  {
    role: 'general'
    name: generalDeploymentName
    model: modelGeneral
    capacity: modelCapacityGeneral
    raiPolicyName: 'rai-tf-strict'
  }
  {
    role: 'exam'
    name: modelExam.deploymentName
    model: modelExam
    capacity: modelCapacityExam
    raiPolicyName: 'rai-tf-strict-outbound'
  }
]

@batchSize(1)
resource modelDeployments 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = [
  for d in deployments: {
    parent: ai
    name: d.name
    sku: {
      name: 'GlobalStandard'
      capacity: d.capacity
    }
    properties: {
      model: {
        format: 'OpenAI'
        name: d.model.name
        version: d.model.version
      }
      // Pins the version the evaluation measured (GPT-5.1 2025-11-13, D7; reconfirmed by DEV-094 and DEV-095): a newer
      // version is a deliberate parameter change, never a silent upgrade.
      versionUpgradeOption: 'NoAutoUpgrade'
      raiPolicyName: d.raiPolicyName
    }
    dependsOn: [
      raiPolicies
    ]
  }
]

output deploymentNames string[] = [for (d, i) in deployments: modelDeployments[i].name]

@description('Role (general, exam) -> deployment name, model, version, capacity and RAI policy (main.bicep FOUNDRY_MODEL_DEPLOYMENTS).')
output modelDeployments object = toObject(
  deployments,
  d => d.role,
  d => {
    deploymentName: d.name
    model: d.model.name
    version: d.model.version
    sku: 'GlobalStandard'
    capacity: d.capacity
    raiPolicyName: d.raiPolicyName
  }
)
