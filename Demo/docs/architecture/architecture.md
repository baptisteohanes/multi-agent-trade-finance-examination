---
title: Agentic Trade Finance demo architecture
description: How the agentic trade finance demo is built on Azure, from the business flow to components, runtime flows, deployment, identity and the main design choices
ms.topic: overview
---

## 1. Overview

The demo shows how AI agents can help a bank examine documents presented under a letter of credit, while people keep every decision. Six agents on Microsoft Foundry read the documents and propose fields, findings and drafts. A deterministic workflow decides what happens next. People review and sign their decisions in a web workbench, and the bank systems that act on a decision check the signed approval themselves before they release a hold or a payment.

Everything runs on synthetic data and can be deployed and removed in one step.

| Aspect            | Value                                                                                                                                                                        |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Scope             | One resource group, `rg-cs22demo-<env>-sdc`, in Sweden Central, plus the infrastructure group that the Container Apps platform creates                                       |
| Data              | Synthetic only: a fictional bank in Dubai, fictional customers and simulated bank systems                                                                                    |
| Security posture  | Demonstration, not production. Data stores are private; the other services are public and protected by Microsoft Entra ID and managed identities. Not validated or certified |
| Deploy and remove | `azd up` to deploy; `azd down` plus a script that removes the Entra objects                                                                                                  |
| Cost              | About USD 99 per month while idle, with a budget alert at USD 300 ([cost and teardown](cost-and-teardown.md))                                                                |

The business stages covered are intake and extraction, examination against UCP 600 (gate G1), Murabaha structuring and Sharia review (gate G2, with referral to the Higher Sharia Authority), sanctions screening and holds (gate G3), second approval and payment (gate G4), deadlines and escalation, evidence and replay, and stopping an agent.

## 2. How a case flows

1. Trade operations registers the presentation in the workbench and uploads the documents. Each file is scanned for malware, fingerprinted with SHA-256 and stored. The five-banking-day examination clock starts at registration.
2. When trade operations submits the case, the workflow checks the documents for prompt injection, reads their layout with Document Intelligence and asks the extraction agent to propose the fields. A person reviews every field.
3. The examination agent checks the documents against UCP 600 and proposes findings with citations. An examiner reviews them and signs gate G1: compliant, or refusal.
4. For a Murabaha financing, the Sharia agent drafts a memo for the Sharia board, which signs gate G2. The board either approves or refers the case to the Higher Sharia Authority and waits for its ruling.
5. The screening agent explains any sanctions or anti-money-laundering hit. When a hold is placed, only a compliance officer can release it, by signing gate G3.
6. The release agent prepares the payment instruction. Above USD 100,000, a second approver who has not signed before signs gate G4. The payment hub checks the signed approvals and releases the payment. The case summary agent writes the closing summary and the case is sealed.

At every step the agents only propose. The workflow moves the case forward, and only a signed human decision can open a gate.

## 3. Components

![Logical and component view](../schematics/01-context-components.svg)

*How to read it: people use the workbench on the left; the workflow in the middle drives the agents in Foundry; agents reach bank data only through API Management and the MCP adapters; the simulated bank systems on the right check signed approvals before they act. The magenta arrow is the kill-switch write, which only the workflow can make.*

The demo has nine applications and one operations job.

| Component                                                                   | Runs on                                                        | What it does                                                                                                                                                               |
| --------------------------------------------------------------------------- | -------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workbench`                                                                 | Container App (web app and API)                                | The only place where people decide. Shows each of the 11 personas its own view, a read-only console of the bank systems, notices, case replay, and agent stop and re-arm   |
| `approval-service`                                                          | Container App                                                  | Checks that the signer has just signed in again, enforces segregation of duties, signs the approval with a Key Vault key and keeps an append-only record of every approval |
| `workflow`                                                                  | Azure Functions (Flex Consumption) with Durable Task Scheduler | Runs one orchestration per presentation: states, gates, deadlines and retries. Calls the agents, owns the kill switch and sends notices                                    |
| `docs-service`                                                              | Container App with a ClamAV sidecar                            | Receives documents, scans them for malware before anything reads them, checks for prompt injection, extracts the layout and stores the fields for review                   |
| `mcp-adapters`                                                              | Container App                                                  | The backend of the 8 MCP servers and 21 tools the agents use: citation checks, Murabaha sequence rules, rulebook search and case data                                      |
| `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub` | Container Apps                                                 | Simulated bank systems. The hold release, refusal intake and payment hub each verify the signed approval before they act                                                   |
| `ops-runner`                                                                | Container Apps job, started by hand, no inbound access         | The operator's only way into the private database and storage: schema, database users, seed data, reset and warm-up                                                        |
| Microsoft Foundry                                                           | One account with six projects                                  | One agent per project, running GPT-5.1. Also hosts the content filters, Document Intelligence and Prompt Shields                                                           |
| API Management                                                              | Developer tier                                                 | The single door to agent tools: checks the agent's token and allow-list, the kill switch and rate limits, and logs every call                                              |

The design rests on six principles:

* Agents only propose; they never approve anything
* Deterministic code and signed human decisions drive every state change
* The system that acts verifies every human decision itself
* Every state change is recorded in a tamper-evident, hash-chained journal
* Each agent can reach only its own tools and can be stopped on its own
* The relationship manager sees a neutral status only, so a customer is never tipped off about a screening hit

## 4. Runtime flows

### 4.1 Agent step and tool call

![Tool-call and auth chain](../schematics/02-tool-call-auth-chain.mermaid.svg)

*How to read it: time runs from top to bottom; each arrow is a call, labelled with the identity that makes it.*

1. Before each agent step, the workflow checks that the agent is not stopped, records that the step is in progress, and calls the agent in its Foundry project with its own managed identity.
2. When the agent needs data, it calls its MCP server on API Management with a token for its own project identity. API Management checks the token, that this agent may use this server, that its kill switch is set to running, and the rate limits. It then calls `mcp-adapters` with its own identity.
3. `mcp-adapters` accepts calls from API Management only, checks again that the agent owns the server and that a step is in progress, and calls the bank system. It answers within 90 seconds or returns `pending`, because Foundry ends a tool call after 100 seconds.
4. Tools that change something need an approval, which the workflow grants only for the actions it expects. The agent returns its proposal as strict JSON, the workflow checks it, and the journal records the Foundry run ID.
5. Foundry reports a refused tool call (401 or 403 from API Management) as a generic error. The workflow therefore treats any tool error as a failed step, retries it, and then places the case in the manual queue. The real cause is visible in the API Management gateway logs in Log Analytics.
6. When the model is busy (HTTP 429), the workflow waits as asked and retries the whole step with a fresh conversation, up to three times within a 600-second budget.

### 4.2 Human decisions and signed approvals

1. To sign a gate, stop an agent or re-arm it, the person must sign in again (step-up). The workbench asks Entra ID for a fresh sign-in and rejects a token whose sign-in time (`auth_time`) is too old.
2. The workbench sends the decision to `approval-service` together with the person's token. `approval-service` checks the token, the person's role, that the sign-in is less than five minutes old, the gate state and segregation of duties. It then signs an approval token (ES256) with a key held in Key Vault and stores it.
3. The workbench tells the workflow which approval was signed. The system that acts (the workflow, the refusal intake, the hold release or the payment hub) verifies the approval itself: the signature with the Key Vault public key, that the approval is meant for it, that it matches the evidence, the role, segregation of duties, and that it has not been used before.

Signing always goes through a real browser sign-in by the persona. No password flow and no application token can sign. For automated scenario runs, the runner drives the real workbench in a visible browser and either pauses for the operator or fills in the persona's Temporary Access Pass itself ([scenario runner](../runbook/scenario-runner.md)). A password-flow test client can be created on request; it works only if the tenant owner exempts the demo users from MFA, and it is off by default.

The access token carries no claim that proves MFA was used, so the demo shows that the sign-in was fresh, not how the person authenticated.

### 4.3 Stopping and re-arming an agent

An agent can be stopped by the model owner or the head of trade operations, and re-armed only by the head of trade operations, both with step-up. The workflow is the only component allowed to change the kill switch, which has two layers:

* A flag in the database, which the workflow checks before each agent step
* A value in API Management, which refuses the agent's tool calls

A change in API Management takes a few seconds to apply. A stop therefore sets the database flag first, so the next step is blocked at once, then updates API Management and waits until it reads back `stopped`. A re-arm works the other way round: API Management first, then the database flag. The journal records the change only after the read-back confirms it. Redeploying the demo never re-arms a stopped agent.

### 4.4 Deadlines and notices

The demo has no simulated clock. Seeded dates are relative to the day of the run, using a Dubai banking calendar. When a case starts late, overdue escalations fire at once. Notices appear in the workbench and are sent by email through Azure Communication Services. They carry only the case reference, gate, deadline and a link, after a filter that removes any term that could tip off a customer.

### 4.5 Intake, manual queue and manual payment release

Nothing is analysed until trade operations presses "Submit for examination", so the agents never start on an incomplete set of documents. The clock keeps running while the case waits. If the next escalation arrives first, the case enters the manual queue and keeps waiting for the submission.

When a step fails after its retries, the case waits in the manual queue at the point where it failed. A team lead or the head of trade operations can ask for that step to run again, with step-up and a limited number of attempts per case. Only the failed step runs again. A refused signature, a refused payment or a rejected refusal package is never retried.

When the payment hub refuses the release agent's instruction (for example, an expired fee quote or an open hold), payments operations can release it by hand at the hub through the workbench. The workflow completes the case only after it reads the release from the hub itself.

## 5. Workflow state machine

![Presentation workflow state machine](../schematics/03-presentation-state-machine.svg)

*How to read it: the main path runs from `RECEIVED` to `SEALED`; the gates G1 to G4 sit on the transitions; the overlays apply on top of any state.*

The main path is `RECEIVED`, `EXTRACTED`, `UNDER_EXAMINATION`, `AWAITING_DECISIONS`, `CLEARED`, then `RELEASED` or `REFUSED`, and finally `SEALED`.

* A referral to the Higher Sharia Authority at G2 parks the case in `AWAITING_HSA_RULING`. An endorsed ruling resumes it; a rejected ruling closes it without payment (`CLOSED_NO_RELEASE`, then `SEALED`).
* Three overlays apply on top of any state: `HOLD` (a screening hold is open), `STOPPED` (an agent is stopped) and `MANUAL_QUEUE` (a step failed or a deadline passed).
* G3 has a single outcome, release. Keeping the hold needs no decision.
* G4 applies above USD 100,000 equivalent, using a fixed synthetic exchange rate. When a fee quote expires before payment, G4 opens again, at most three times.

Events and payloads are defined in [interfaces §6](interfaces.md#6-workflow-contract).

## 6. Deployment and network

![Deployment view](../schematics/04-deployment-resources.svg)

*How to read it: everything inside the virtual network box is private; the services outside it are public and protected by Entra ID.*

### 6.1 Resources

| Area        | What is deployed                                                                                                                                                                                       |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Compute     | A Container Apps environment (Consumption profile) with eight apps that scale from zero to three replicas, plus the `ops-runner` job; one Function app on Flex Consumption with Durable Task Scheduler |
| AI          | One Foundry account with six projects; two GPT-5.1 Global Standard deployments, `gpt-51-general` (500K tokens per minute) and `gpt-51-exam` (250K); content filters and a tipping-off blocklist        |
| Data        | Azure SQL Database serverless (pauses after 60 minutes idle), one storage account and a Key Vault that holds only the approval signing key. All three are private                                      |
| Integration | API Management Developer, Azure Communication Services Email, Azure Container Registry Basic                                                                                                           |
| Monitoring  | Log Analytics (1 GB daily cap) and Application Insights                                                                                                                                                |
| Governance  | A USD 300 monthly budget with alerts, and tags that mark the estate as a synthetic-data demo meant to be torn down                                                                                     |

Microsoft Entra objects (three app registrations, eleven persona users and their role assignments) are created by scripts, not by Bicep. Foundry agents are created after deployment and deleted before teardown. The full inventory is in the [resource table](resource-table.md).

One small resource lives outside the estate: a Consumption-tier API Management instance that checks the generated tool policies compile before each deployment. It costs nothing while idle and is removed in the final cleanup.

### 6.2 Network layout

The demo uses one virtual network, with no hub-and-spoke topology.

| Range           | Name                  | Holds                                                                     |
| --------------- | --------------------- | ------------------------------------------------------------------------- |
| `10.60.0.0/22`  | `vnet-cs22demo-<env>` | The whole address space                                                   |
| `10.60.0.0/24`  | `snet-cae`            | The Container Apps environment (eight apps and the job)                   |
| `10.60.1.0/26`  | `snet-func`           | The Function app's outbound integration                                   |
| `10.60.1.64/27` | `snet-pe`             | The private endpoints for Storage (blob, queue, table), Key Vault and SQL |
| `10.60.2.0/24`  | reserved              | A future API Management inside the network                                |

Each private endpoint registers itself in a private DNS zone linked to the network, so the apps reach Storage, Key Vault and SQL by their usual names. Outbound internet traffic uses Azure default outbound access, which is enough to reach Entra ID, Foundry, Document Intelligence and Communication Services, so no NAT gateway is needed.

### 6.3 What is private and what is public

Storage, Key Vault and SQL are private because an organisational policy requires it, and because they hold the bank data and the signing key. The other services stay public for a practical reason in each case, and each one is protected by Entra ID.

| Service                                                                     | Why it is public                                                                    | How it is protected                                                                                                    |
| --------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| API Management                                                              | Foundry runs outside the virtual network and must reach the agent tools             | Token validation, per-agent allow-list, kill switch, rate limit and daily quota                                        |
| Container Apps                                                              | Browsers reach the workbench, and API Management reaches `mcp-adapters`             | Built-in authentication on every app except the workbench, which accepts only listed callers, plus role checks in code |
| Function app                                                                | The workbench and `sim-screening` call the workflow API                             | Built-in authentication with the same caller lists, plus checks in code; no function keys                              |
| Foundry, Communication Services, Durable Task Scheduler, Container Registry | Managed services used over Entra ID; a private registry would need the Premium tier | Entra ID only, with local authentication turned off                                                                    |

## 7. Identity and trust

![Identity, roles and trust](../schematics/05-identity-roles-trust.svg)

*How to read it: users, agent project identities and service identities each hold roles on one of three Entra app registrations; the arrows show who may sign, verify, change the kill switch and administer the database.*

### 7.1 Who calls whom

Every app, API Management and the job have their own user-assigned managed identity. No service uses a password, key or connection string.

| Caller                           | Identity used                                              | What the receiver checks                                                                                         |
| -------------------------------- | ---------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| A person in the browser          | Their Entra user account, with a persona role              | The token, the persona role, and a fresh sign-in for signing, stop and re-arm                                    |
| Workbench to services            | `id-workbench`, plus the person's token when a person acts | That the workbench is an allowed caller; the person's token, checked by the receiver                             |
| Workflow to services and Azure   | `id-workflow`                                              | That the workflow is an allowed caller; Azure role-based access for Foundry, Key Vault, API Management and email |
| Agent to API Management          | The managed identity of the agent's Foundry project        | The token, the agent's allow-list and its kill switch                                                            |
| API Management to `mcp-adapters` | `id-apim`                                                  | Only API Management may call; the agent must own the server and have a step in progress                          |
| `mcp-adapters` to bank systems   | `id-mcp-adapters`                                          | That the adapters are an allowed caller, plus the route's role                                                   |
| Any service to data stores       | Its own identity, over the private endpoint                | Network path and Entra role; each service is its own database user                                               |
| Operator to `ops-runner`         | The deployment identity                                    | Azure role-based access; the job's identity administers the database                                             |

### 7.2 Who may do what

| Capability                                  | Who may do it                                                                                        |
| ------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| Sign an approval                            | `approval-service` only                                                                              |
| Verify an approval                          | The workflow and the simulated trade-finance, core-banking and payment-hub systems (public key only) |
| Change the kill switch                      | The workflow only                                                                                    |
| Call an agent                               | The workflow only                                                                                    |
| Call an agent's tools                       | That agent's own project identity only                                                               |
| Call `mcp-adapters`                         | API Management only                                                                                  |
| Administer the database                     | The `ops-runner` job only, started only by the deployment identity                                   |
| Create agents and the demo's Entra objects  | The deployment identity only; no workload identity holds a Microsoft Graph permission                |
| Resume a failed step                        | A team lead or the head of trade operations, with step-up                                            |
| Reach a data store from outside the network | Nobody                                                                                               |
| Read a stored secret                        | Nobody: the demo stores no secrets                                                                   |

The full matrix is in [interfaces §12](interfaces.md#12-managed-identities-and-role-assignments) and [interfaces §21](interfaces.md#21-network-paths-and-data-plane-access-matrix-new).

### 7.3 Segregation of duties

Segregation of duties is enforced on the server, by comparing Entra object IDs, and checked a second time by the system that acts:

* The person who edits a finding cannot approve it
* Only a compliance officer can sign G3
* The same person cannot sign both G2 and G3
* The G4 approver cannot be anyone who signed earlier gates of the case
* Each approval can be used only once by each acting system
* Agents hold no approval rights

Details are in [interfaces §18](interfaces.md#18-segregation-of-duties-server-side-compared-by-oid).

## 8. Data

One serverless SQL database holds one schema per owner, standing in for separate bank systems.

| Schema       | Owner                                                             |
| ------------ | ----------------------------------------------------------------- |
| `wf`, `tf`   | The workflow (case state, decisions, journal)                     |
| `doc`        | `docs-service` (documents and extracted fields)                   |
| `apr`        | `approval-service` (gates and approval tokens)                    |
| `tfs`        | Simulated trade-finance system                                    |
| `cbs`, `aml` | Simulated core-banking system                                     |
| `scr`        | Simulated screening system                                        |
| `pay`        | Simulated payment hub                                             |
| `dir`        | Reference data and settings, written only by the `ops-runner` job |

Each service connects as its own database user and can write only to its own schema. Some services read another schema directly; each such read is a labelled demo shortcut, and no service writes to another's schema. The workflow reads other systems' data through narrow read-only views. The workbench cannot write to the database at all and cannot see those views; every change it makes goes through a service API.

One storage account holds the scenario packs, the original documents, a layout cache keyed by document hash, the evidence records (with time-based immutability), auditor exports and the Function app's own files.

## 9. Operating the demo

The operator deploys with `azd` from their own machine, signed in interactively with MFA. For unattended runs, the same commands can run as a certificate-based service principal, because the tenant's MFA policies apply only to user sign-ins. Persona sign-in for gates is always interactive.

The operator machine manages Azure resources but never reaches the private data stores. Every database and storage task (schema, users, seed data, reset, warm-up) runs inside the network in the `ops-runner` job.

Deployment runs through `azd` hooks:

1. `preprovision` creates the Entra apps and users, the container registry and imports the pinned ClamAV image
2. Bicep deploys the resources; the agent tool APIs start with a policy that refuses every call
3. `postprovision` writes the content-filter blocklist, assigns app roles, prepares the database through the job, creates the kill-switch values and turns on the real tool policies
4. `predeploy` refuses to continue unless the tool policies are active
5. `azd deploy` deploys the apps; if the Function app deployment fails, a zip deployment is the fallback
6. `postdeploy` creates the Foundry agents and, on request, seeds the scenarios

Teardown reverses this: `predown` deletes the Foundry agents and saves the resource names, `azd down --force --purge` removes the estate, `postdown` cleans up what remains, and `verify-teardown` confirms that nothing is left.

Before a demonstration, the operator turns on the warm window (`DEMO_WARM=true`) and runs the warm-up script, so the apps and the database are ready within the 100-second tool-call limit.

Step-by-step instructions are in the [runbook](../runbook/README.md).

## 10. Key design choices

| Choice                                                                             | Why                                                                                                                                       |
| ---------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| One Foundry project and managed identity per agent                                 | Each agent's tool access can be allowed, logged and stopped on its own, and one agent can never use another's tools                       |
| A deterministic Durable workflow drives every state change                         | The case follows the same rules every time and can be replayed; the model never decides a transition                                      |
| Approvals are signed tokens verified again by the system that acts                 | A compromised workbench or workflow cannot forge an approval, and each approval can be used only once                                     |
| API Management is the single door to agent tools                                   | One place enforces identity, allow-lists, the kill switch, rate limits and logging for every tool call                                    |
| A two-layer kill switch with a single writer                                       | A stop blocks the next step at once and the tools shortly after; with one writer, the two layers cannot disagree                          |
| Private data stores, reached by the operator only through a job inside the network | Policy requires private access for Storage, Key Vault and SQL; a job avoids a jump box or opening a firewall                              |
| API Management Developer tier, outside the network                                 | Foundry must reach the tools from outside the network, and the Developer tier keeps cost low; the gap is covered by Entra ID on every hop |
| A user-assigned identity for every app                                             | Each app's built-in authentication must list the identities of its callers, and those must exist before the apps do                       |
| Tool errors count as failed steps; causes are read from API Management logs        | Foundry hides the API Management refusal behind a generic error, so the logs are the only reliable source                                 |
| Signing needs a fresh, interactive sign-in by the person                           | It proves that a person decided at that moment; no stored password or app token can sign                                                  |
| No NAT gateway                                                                     | Default outbound access reaches every service the demo needs, so a NAT gateway would only add cost                                        |
| GPT-5.1 on Global Standard, two deployments                                        | Pay per token, so capacity costs nothing while idle; the examination agent gets its own capacity                                          |
| A warm window before each demonstration                                            | A cold app or a paused database could exceed Foundry's 100-second tool-call limit                                                         |
| Built-in roles assigned by ID, not by name                                         | Role names change (for example, "Azure AI User" became "Foundry User"), but IDs do not                                                    |

The exact values behind these choices (audiences, role IDs, settings and limits) are in [interfaces](interfaces.md) and the [resource table](resource-table.md).

## 11. What the demo simplifies

The demo deliberately stops short of a production design in these ways:

* Single region, no zone redundancy and no disaster recovery
* No landing zone, hub-and-spoke network, Application Gateway, web application firewall, Azure Firewall, ExpressRoute or Privileged Identity Management
* Only Storage, Key Vault and SQL are private; API Management is the Developer tier (no SLA) and is not inside the network
* Functions on Flex Consumption with Durable Task Scheduler, rather than zone-redundant Functions Premium
* Foundry basic setup, with Microsoft-managed storage rather than bank-owned stores
* One project managed identity per agent, rather than Microsoft Entra Agent ID
* One database with a schema per simulated system, with some labelled cross-schema reads, rather than separate systems of record
* A two-layer kill switch; disabling the agent's identity is not implemented
* A software-protected signing key, unlocked evidence immutability and Global Standard model deployments
* ClamAV signatures fixed when the image is built
* The refusal intake acknowledges with a SHA-256 digest bound to the signed G1 approval, not with its own signature
* Foundry-created agent identities left after a failed teardown must be deleted by a tenant administrator
* The optional deployment service principal holds subscription Owner and tenant-wide Microsoft Graph application permissions
* The bank systems are simulations over a synthetic dataset

The security trade-offs and accepted risks are in the [security posture](security-posture.md).

## 12. Optional extension: Fabric Real-Time Intelligence

![Fabric Real-Time Intelligence flows](../schematics/06-fabric-rti-flows.mermaid.svg)

*How to read it: everything in this view is optional and off by default; the existing estate is unchanged, and the overlay only reads from it or receives events from it.*

A Microsoft Fabric overlay is designed but not built. It is opt-in, off by default, and visible to the operator only. It adds three capabilities, in build order:

1. A real-time dashboard that queries the existing Log Analytics and Application Insights data in place
2. A live event stream: after each journal entry is committed, the workflow publishes an allow-listed summary to Event Hubs, which Fabric stores in an Eventhouse. Publishing is best-effort and never changes the journal
3. If a keyless path proves possible, export of the API Management gateway logs to Event Hubs

The Fabric capacity runs only in declared windows of at most 24 hours, guarded by an hours ledger and an automatic suspend. The planned extra cost is about USD 29 to 41 per month.

## 13. Glossary

| Term                      | Meaning                                                                                                                      |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| AML                       | Anti-money laundering                                                                                                        |
| Approval token            | A signed record (ES256 JSON Web Signature) of one person's decision at one gate                                              |
| Built-in authentication   | The Container Apps and Functions feature (also called Easy Auth) that checks Entra tokens before the app runs                |
| Durable Task Scheduler    | The managed backend that stores the workflow's orchestration state and timers                                                |
| Gate (G1 to G4)           | A point where the workflow waits for a signed human decision: G1 examination, G2 Sharia, G3 hold release, G4 second approval |
| HSA                       | Higher Sharia Authority, the UAE body that rules on Sharia questions referred by the bank's Sharia board                     |
| Kill switch               | The control that stops one agent from running steps and calling tools                                                        |
| MCP                       | Model Context Protocol, the protocol the agents use to call tools                                                            |
| Murabaha                  | An Islamic financing structure in which the bank buys goods and sells them to the customer at a disclosed mark-up            |
| Persona                   | A demo user with one business role, such as Examiner or Compliance Officer                                                   |
| Prompt Shields            | The Azure AI Content Safety check that detects instructions hidden in documents                                              |
| Relationship manager (RM) | The bank employee facing the customer, who must not learn about screening hits                                               |
| Segregation of duties     | The rule that different people must perform certain steps of the same case                                                   |
| Step-up                   | A fresh sign-in required just before a sensitive action                                                                      |
| Temporary Access Pass     | A time-limited Entra sign-in code used for the demo personas                                                                 |
| Tipping off               | Revealing to a customer that they are under AML or sanctions review, which is prohibited                                     |
| TPM                       | Tokens per minute, the throughput limit of a model deployment                                                                |
| UCP 600                   | The ICC Uniform Customs and Practice for Documentary Credits, the rulebook for examining letter-of-credit documents          |

## 14. Related documents

* [Interfaces](interfaces.md): every contract between components, including routes, tokens, events, roles and settings
* [Resource table](resource-table.md): every Azure resource, parameter and output
* [Security posture](security-posture.md): how each endpoint is protected and which risks are accepted
* [Cost and teardown](cost-and-teardown.md): cost figures and the teardown procedure
* [Schematics](../schematics/README.md): the diagrams and how to regenerate them
* [Runbook](../runbook/README.md): deploying, running the demo and tearing it down
* [Scenarios](../scenarios.md): the scenario catalogue
