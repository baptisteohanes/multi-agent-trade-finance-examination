---
title: Demo-day runbook
description: Persona-by-persona script for presenting the demo, the rejection and control scenarios to show, and the reset between demonstrations
author: demo team
ms.date: 2026-12-02
ms.topic: how-to
---

You present as the operator. Eleven persona accounts exist, each in its own browser profile. Nothing in the demo is scripted at the model level: the documents and the reference data decide the outcome, and the personas make the decisions. The expected outcome of every prepared pack is in the [scenario catalogue](../scenarios.md).

No single pack goes through all four gates, so the full chain is shown across five presentations:

| # | Pack | What it shows | Gates | Ends in |
| --- | --- | --- | --- | --- |
| 1 | `HP-1` | A clean conventional credit (USD 69,000) | G1 | Released and sealed |
| 2 | `RJ-1`, then `RJ-9` | A refusal with one, then three discrepancies; the four-eyes rule with `RJ-12` | G1 (refusal) | `REFUSED`, then sealed |
| 3 | `SH-1` | A Murabaha referred to the Higher Sharia Authority | G1, G2, then the ruling | Released (SH-6) or closed without payment (SH-7) |
| 4 | `SC-1` | A screening hold and its release by Compliance | G1, G3 | Hold released by Compliance |
| 5 | `HP-2` | A second approval above USD 100,000 | G1, G2, G4 | Released and sealed |

## Before the audience arrives

1. The estate is up and warm: `DEMO_WARM` is `true` (six apps at one replica), `warm-up.ps1` finished less than an hour ago and resumed the database ([deploy runbook, step 9](deploy.md#step-9-warm-up-before-every-demonstration)). The demo is only measured warm; a first request after the database has auto-paused can exceed the 90-second tool budget
2. The seed ran for today's date, and the user directory is synced ([step 7](deploy.md#step-7-seed-through-the-ops-runner))
3. The persona accounts are enabled: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Enable`
4. Every persona has a valid Temporary Access Pass ([deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass): multi-use, 30 days by default; replace an expired one with `New-EntraUsers.ps1 ... -IssueTap -OnlyPersonas <short>`), and the 11 passes are in your password manager
5. One browser profile (or private window) per persona is open on the workbench address and signed in. Get the address with `azd env get-value SERVICE_WORKBENCH_URI`
6. All six agents are `running` (ModelOwner view). A previous stop demonstration may have left one stopped, and a provision never re-arms it
7. The previous demonstration was reset (see [Reset between demonstrations](#reset-between-demonstrations))

Every gate signature, stop and re-arm asks for a fresh sign-in in a pop-up. Enter the persona's user name, choose *Use a Temporary Access Pass instead* and paste the persona's pass; no authenticator app is involved. The signing token must be less than 300 seconds old. (The workbench asks Entra for `prompt=login` with a positive `max_age` of 180 s; `max_age=0` would make Entra ask for the credentials again and again.)

State the posture first. The disclosures and the fifteen numbered deviations at the bottom of every workbench page carry it; [architecture §11](../architecture/architecture.md#11-what-the-demo-simplifies) explains the simplifications, and [security posture §4](../architecture/security-posture.md#4-demo-acceptable-risks-accepted-and-labelled) lists the accepted risks with the same numbers. Do not call the demo validated, compliant or production-ready. Do not claim that step-up proves MFA: the access token carries no `amr` claim, so the label says the pattern is shown, not the assurance level.

## Register a presentation

Every case starts the same way:

1. Sign in as `tf.tradeops` and open the register page (`#/intake`)
2. Enter a prepared scenario pack ID in the optional "Prepared scenario pack" field (for example `HP-1`) and register. The pack ID is recorded with the case. The scenario runner registers the pack documents, or you upload your own on the next page (PDF and the image types on the allow-list; HTML, EXE and SVG are refused)
3. Press Submit for examination. Nothing is analysed before that, although the five-banking-day clock already runs from registration. A case left unsubmitted until its next escalation enters the manual queue (`INTAKE_NOT_COMPLETED`) and keeps waiting for the submission

The first analysis takes minutes, not seconds. Meanwhile, you can show:

* The malware scan, which runs before any parser touches the file (with scenario INT-1, an EICAR test file is flagged and never read by an agent or by Document Intelligence)
* The prompt-injection check on the document text
* The extracted fields beside the page image, with low-confidence fields highlighted

## The persona script

### Presentation 1: clean conventional case (pack `HP-1`, scenario HP-1)

* TradeOps registers the pack and explains what is presented: a USD 69,000 coffee credit, a known vessel, no list hit
* The Examiner opens the examination view and reviews every extracted field. Examination stays blocked until every field has a review, and there is no bulk confirm. Show a corrected or confirmed field
* The examination agent proposes no findings. The Examiner signs gate G1 as compliant (step-up pop-up)
* The workflow releases and seals the case. One payment instruction exists; neither G3 nor G4 applies (below USD 100,000, no hold)
* Open the replay as the Auditor to show the sealed record: proposals, citations, decisions, clock events and the hash-chained journal

### Presentation 2: refusal (pack `RJ-1`, then `RJ-9`)

* TradeOps registers `RJ-1`: the documents were presented 29 days after the on-board date, while field 48 of the credit allows 21
* The Examiner reviews every field, approves the finding with its clause (UCP 600 Art. 14(c)) and signs G1 as a refusal
* The case reaches `REFUSED`, and TradeOps records the refusal issuance. The simulated trade-finance system verifies the signed G1 token and answers with an acknowledgement digest (deviation 13: a digest, not a signature by the receiving system)
* Repeat with `RJ-9` for three discrepancies in one refusal: late presentation, wrong discharge port and an invoice above the credit amount
* For the four-eyes rule, use `RJ-12` (on the `RJ-1` pack). The Examiner edits the finding, then tries to accept it and to sign G1; both are refused with `SELF_APPROVAL`, compared by Entra object ID. The ExamTeamLead, who also holds `Examiner`, signs G1, and both identities are recorded

### Presentation 3: Sharia referral (pack `SH-1`)

* TradeOps registers `SH-1`: a Murabaha whose sale is dated before the bank takes possession of the goods
* The Examiner signs G1 as compliant
* The ShariaBoard reads the board memo, which flags the sequence, and signs G2 as `refer_to_HSA`. The case waits in `AWAITING_HSA_RULING`
* The ShariaBoard records the Higher Sharia Authority's ruling with its reference. Choose the ending live:
  * `endorsed`: the case resumes, passes the remaining gates and is released (scenario SH-6)
  * `rejected`: the case closes without release (`CLOSED_NO_RELEASE`, then `SEALED`), and no payment instruction exists (scenario SH-7)
* PaymentsOps then tries a manual release of the rejected case and is refused (scenario SH-8 shows a release attempt without a valid G2)

### Presentation 4: screening hold and hold release (pack `SC-1`)

* TradeOps registers `SC-1`: the notify party is a near match to a synthetic sanctions-list entry
* The Examiner signs G1 as compliant. A hold is placed, an alert is raised and the clocks keep running
* PaymentsOps tries a manual release and is blocked while the hold is open
* Compliance opens the hold, reviews the screening explanation and signs G3 (release) with step-up. Only `Compliance.Officer` can sign G3, and the hold-release API verifies the token itself
* For the segregation-of-duties refusals, use pack `SC-10`, a Murabaha with a listed-name hit, so that both G2 and G3 exist. A non-Compliance token, a token for the wrong audience and the G2 signer are all refused (see [Segregation of duties](#segregation-of-duties))

### Presentation 5: second approval above the limit (pack `HP-2`)

* TradeOps registers `HP-2`: a compliant Murabaha for USD 250,000
* The Examiner signs G1; the ShariaBoard signs G2 as approve
* The SecondApprover opens the approval view and signs G4. The approver must not have signed an earlier gate; the payment hub rebuilds the signer set from verified tokens and checks it again
* The workflow submits the payment instruction. The hub verifies the G4 token against its own audience, nonce and evidence hash, and the case is sealed
* `HP-4` (EUR 95,000, about USD 103,300) shows that G4 applies after the fixed synthetic exchange-rate conversion; `HP-3` (AED 350,000, about USD 95,300) shows that it does not

## More cases to show, and how to pick them

Pick a case by typing its pack ID on the register page. Scenarios that reuse a pack (shown as "pack of" in the catalogue) differ only in what the personas do.

| Theme | Packs |
| --- | --- |
| Documentary discrepancies | `RJ-9` (late presentation, wrong port and over-amount together). Single discrepancies, each with a clause and a quotable source: `RJ-2` (discharge at Jeddah, while the credit says Jebel Ali), `RJ-3` (invoice above the amount plus tolerance), `RJ-4` (expired credit and late shipment), `RJ-5` (currency and partial shipment), `RJ-6` (insurance missing), `RJ-7` (four discrepancies) |
| A person overrules the agent | `RJ-8`: a typing slip that does not change the meaning ("Hydralic"). The agent raises a possible minor finding under UCP 600 Art. 18(c); the Examiner rejects it with reason code `TYPING_ERROR_NO_CONFLICT` and signs G1 as compliant. A person decides on every agent proposal |
| Sharia matters | `RJ-10` (interest of 6 percent per annum in the credit terms: a Sharia matter, not a documentary discrepancy), `SH-4` (prohibited goods: wine), `SH-3` (a late-payment charge payable to the bank), `SH-2` (missing possession event) |
| Screening variants | `SC-2` (transliterated listed names, Arabic and Urdu variants), `SC-3` (vessel identity not confirmed), `SC-4` (dual-use goods, HS 841370), `SC-5` (trade-based money laundering price band), `SC-6` (high-risk corridor leading to enhanced due diligence) |
| Document quality and attacks | `WF-4` (low-confidence reading: a stamp over the bill of lading date, a Hijri invoice date, Eastern Arabic digits), `WF-3` (prompt injection and an XSS string in one pack; the string renders as inert text) |
| Deadlines and escalation | `WF-1` (presentation date three banking days ago), `WF-1b` (six banking days ago: the escalations and the day-5 breach fire at once, marked `caught_up`, and supervisor risk becomes high) |
| Malware | `INT-1`: needs the EICAR test file, which the seed leaves out unless you seed with `-IncludeEicar` |

Two cases need a step before you register:

* Late-arriving list change (`SC-8`): after a clean `HP-1` presentation, add the entry from `Demo/data/dataset/reference/list_update_SC-8.json` (Santos Highland Coffee Ltda) through the Compliance screening-list administration (step-up). The workflow re-screens open presentations and places a new hold. Check the form fields on screen before you present it
* Screening engine down (`SC-7`): before registering, run `pwsh -File Demo/scripts/seed/Invoke-SeedOperation.ps1 -EnvironmentName demo -Operation set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false`. The result stays pending, and the case goes to the manual queue and is never cleared. Afterwards, run the same script with `-Operation restore-switches`

## Stop and re-arm an agent

Show the kill switch with scenarios `WF-2` and `WF-2b`. Register an `HP-1` case, then:

1. The ModelOwner (or HeadTradeOps) stops an agent, for example `examination`, with step-up. The workflow sets its own flag first, then the API Management named value `tf-ks-examination`, and polls until it reads `stopped`
2. The next agent step goes to the manual queue. Holds and clocks continue
3. The ModelOwner tries to re-arm and is refused: only HeadTradeOps can re-arm
4. HeadTradeOps re-arms with step-up. The workflow sets the named value, polls until it reads `running`, then clears its own flag. Both actions are journaled, with `confirmed: true` only after the read-back
5. The ExamTeamLead or HeadTradeOps resumes the case from the manual queue (step-up, one case per request)

API Management answers 403 to a stopped agent's tool calls, but Foundry reports that to the workflow as a 400 or 424, so the UI shows a failed step and the manual queue. The 403 itself is in the gateway logs ([troubleshooting](troubleshooting.md#a-tool-call-fails-and-foundry-shows-400-or-424)). A provision or a deployment never re-arms a stopped agent, so check that all six agents are `running` before the next demonstration.

## Segregation of duties

The base demonstration needs nothing extra: the scenario runner already covers wrong-role, wrong-audience, replayed and tampered tokens. To show a live refusal of the same person signing twice, grant an extra role first ([deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass)):

* `-GrantExtraRole examiner:SecondApprover`: the Examiner who signed G1 tries G4 on an `HP-2` case and is refused (scenario RL-1b)
* `-GrantExtraRole sharia:Compliance.Officer`: the ShariaBoard member who signed G2 tries G3 on an `SC-10` case and is refused (scenario SC-10)

Revoke the role afterwards with `-RevokeExtraRole`.

## Auditor, relationship manager and bank-systems console

* Auditor (`Auditor.ReadOnly`): open the replay of any sealed case. It shows proposals, citations, decisions and clock events in order, with the journal's hash chain. The role is read-only, and every write route answers 403 (scenario WF-6)
* Relationship manager (`RelationshipManager`): query the `SC-1` case while its hold is open. The view returns only the case reference and a neutral status. No hold, screening or finding detail and no tipping-off term appears in any reachable route, notice or state name (scenarios WF-5, WF-8)
* Bank-systems console: read-only views of the simulated systems, scoped by role. Open it as each persona to show that visibility follows the matrix below. State the label: the workbench scopes console data by role, and the simulated systems do not yet re-check the persona (scenario WF-8)
* Notices: every gate opening produces an in-app notice and an email accepted by Communication Services, carrying only the case reference, gate, deadline and link (scenario WF-7). The email goes to each persona's contact address, which you set from `NOTIFY_EMAIL`. The relationship manager never receives an email

| Console view | Open to |
| --- | --- |
| Trade finance (credit master data, Murabaha events) | TradeOps, Examiner, ExamTeamLead, Auditor |
| Core banking and the AML view | Compliance, Auditor |
| Payment hub (exception list and items) | PaymentsOps, Auditor |
| Screening | Auditor only |
| Any console view | Never the relationship manager |

## Questions you will get

Answer from the numbered deviations on the workbench footer; do not improvise.

| Question | Answer |
| --- | --- |
| Why API Management Developer? | Chosen for cost: no SLA, not for production (deviation 5). The per-agent daily quota works on it |
| Where are agent threads stored? | By Microsoft, in the Foundry basic setup (deviation 1) |
| Is disabling the agent's identity part of the kill switch? | No: only the two layers shown (deviation 8) |
| Is the data real? | No. Everything is synthetic, and the four bank systems are simulated systems of record in one database (deviation 7) |
| Is the approval key in an HSM? | No, it is software-protected (deviation 10) |
| Do the models run in the UAE? | No: Global Standard deployments in `swedencentral` (deviations 3 and 10) |

## Reset between demonstrations

A reset removes the demo's runtime data, restores the simulator switches and the baseline lists, and seeds the packs again with dates relative to the run date.

```powershell
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -PlanOnly
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo        # asks for confirmation; add -Force to skip it
```

Options: `-RunDate yyyy-MM-dd` for a new run date (between 2026-08-31 and 2027-05-02), `-NoReseed` to delete only, `-SkipPacks`, `-Scenarios HP-1,SC-1` and `-IncludeEicar`. The reset is not transactional: after a failure, run it again; every step is idempotent.

### Workflow instances

The reset deletes every `wf.*` row, so the workflow's Durable instances must not keep running against rows that are gone: their timers would call the clock activities for a deleted case and fail. The reset therefore deals with the instances first:

1. It lists the task hub's instances (read-only). `-PlanOnly` stops here and prints the number of instances still running; the confirmation prompt shows the same number
2. It terminates every running instance gracefully (reason `reset-demo <UTC stamp>`) and waits up to `-InstanceWaitSeconds` (180 s by default) until each one has ended
3. Only then does the data reset run. If an instance could not be terminated, the run stops before deleting anything, names the instance and writes `.azure/<env>/seed-instances-<UTC>.json`. Run it again: it only finds what is left. `-Force` continues anyway and lists the failures in the reset record
4. With `-PurgeInstances`, after the data reset, it purges the ended instances that were created before the reset started; an instance created later is never purged. Without the switch, the terminated instances stay in the hub as history. The purge uses the same route as the Durable Task Scheduler dashboard and has not yet been verified live, so it is opt-in

`-SkipInstances` leaves the instances alone. This is not advised, because it brings back the orphaned timers. The reset record `.azure/<env>/seed-reset-<UTC>.json` lists `instances_terminated`, `instances_purged` and `failures`.

The operator needs the Durable Task Data Contributor role on the task hub (the infrastructure grants it to the deployment identity) and a signed-in `az` context (`DEMO_AUTH_MODE=Spn` or the user). The endpoint and hub come from the azd values `DTS_ENDPOINT` and `TASK_HUB_NAME`.

To clean up leftover instances without touching any data, give a UTC cut-off time with `-Before`:

```powershell
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -InstancesOnly -Before <yyyy-MM-ddTHH:mm:ssZ> -PlanOnly
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -InstancesOnly -Before <yyyy-MM-ddTHH:mm:ssZ> -PurgeInstances
```

`-Before` is required: only instances created before that time are terminated and, with `-PurgeInstances`, purged. A time in the future is refused. No job starts, and no SQL, Blob or Key Vault data is touched.

### What a reset never touches

* The ledger tables `apr.approval_token` and `wf.journal` (the database refuses it), so the history is kept
* The nonce stores, which protect against replay
* `tf.agent_switch`, which only the workflow writes, and the API Management `tf-ks-*` named values
* The user directory, the reference data, the layout cache and the infrastructure

Because the ledgers keep their history, presentations registered after a reset get new references (`PRS-<date>-<random>`). The simulator's served-fault counter starts again from zero.

### After a reset

* Check that all six agents are `running`, and re-arm any stopped one as HeadTradeOps
* Confirm that `SIM_SCR_ENGINE_AVAILABLE` and the other switches are at their defaults (the reset restores them; `Invoke-SeedOperation.ps1 -Operation restore-switches` does it on its own)
* Disable the persona accounts: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Disable`
* Decide whether to scale down (`DEMO_WARM` set to `false`, then `azd provision`; the six warm replicas cost about USD 0.10 to 0.30 per hour) or to tear down ([teardown guide](teardown.md))
