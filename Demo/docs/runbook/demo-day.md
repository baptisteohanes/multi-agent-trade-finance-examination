---
title: Demo-day runbook
description: Persona-by-persona script for presenting the demo, the rejection and control scenarios to show, and the reset between demonstrations
author: demo team
ms.date: 2026-11-27
ms.topic: how-to
---

You present as the operator. Eleven persona accounts exist, one browser profile each. Nothing in the demo is scripted at the model level: the documents and the reference data decide the outcome, and the personas make the decisions. The expected outcome of every prepared pack is in the [scenario catalogue](../scenarios.md).

## Before the audience arrives

1. The estate is up and **warm**: `DEMO_WARM` is `true` (six apps at one replica), `warm-up.ps1` finished less than an hour ago, and the database was resumed by it ([deploy runbook, step 9](deploy.md#step-9-warm-up-before-every-demonstration)). The demo is only measured warm; a first request after the database auto-paused can exceed the 90-second tool budget
2. The seed ran for today's date, and the user directory is synced ([step 7](deploy.md#step-7-seed-through-the-ops-runner))
3. The persona accounts are enabled: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Enable`
4. Every persona has a **Temporary Access Pass** that is still valid (`-IssueTap`, [deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass): multi-use, 30 days by default; replace an expired one with `New-EntraUsers.ps1 ... -IssueTap -OnlyPersonas <short>`), and the 11 passes are in your password manager. Every gate signature, stop and re-arm forces a fresh sign-in in a pop-up (`prompt=login` with a positive `max_age` of 180 s; never `max_age=0`, which makes Entra ask for the credentials again and again): enter the persona's user name, choose *Use a Temporary Access Pass instead* and paste the persona's pass; no authenticator is involved. The signing token must be younger than 300 seconds
5. One browser profile (or private window) per persona is open on the workbench address, signed in. Use `azd env get-value SERVICE_WORKBENCH_URI` for the address
6. All six agents are `running` (ModelOwner view). A previous stop demonstration may have left one stopped, and a provision never re-arms it
7. The previous demonstration was reset (see [Reset between demonstrations](#reset-between-demonstrations))

Say the posture first. The disclosures and the fifteen deviations at the bottom of every workbench page carry it, and the [README](../../README.md#fifteen-deviations-from-the-high-level-design) lists the fifteen deviations. Do not call the demo validated, compliant or production-ready, and do not claim that step-up proves MFA: the access token carries no `amr` claim, so the label says the pattern is shown, not the assurance level.

## Register a presentation

Any case starts the same way. Sign in as `tf.tradeops`, open the register page (`#/intake`), enter a prepared scenario pack id in the optional "Prepared scenario pack" field (for example `HP-1`), and register. The pack id is recorded with the case; the pack documents themselves are registered by the scenario runner, or you upload your own documents on the next page (PDF, image types the allow-list accepts; HTML, EXE and SVG are refused). Then press **Submit for examination**: nothing is analysed before that, and the five-banking-day clock already runs from registration. A case left unsubmitted until its next escalation enters the manual queue (`INTAKE_NOT_COMPLETED`) and still waits for the submission.

Expect the first analysis to take minutes, not seconds. On the way you can show:

* the malware scan before any parser touches the file (and, for scenario INT-1, an EICAR file flagged and never read by an agent or Document Intelligence)
* the injection check on the document text
* extracted fields beside the page image, with low-confidence fields highlighted

## The persona script

No single prepared pack triggers all four gates. A Murabaha structure with a list hit would need a pack that does not exist, so the full chain is shown across four presentations. Each uses one pack id and ends in a different place.

### Presentation 1: clean conventional case (pack `HP-1`, scenario HP-1)

* TradeOps registers the pack and says what is being presented: a USD 69,000 coffee credit, known vessel, no list hit
* Examiner opens the examination view and reviews every extracted field. The examination step is blocked until every field has a review row, and there is no bulk confirm. Show a corrected or confirmed field
* The examination agent proposes no findings. The Examiner signs gate G1 as compliant (step-up pop-up, MFA)
* The workflow releases and seals. One payment instruction exists, no G3 and no G4 apply (below USD 100,000, no hold)
* Open the replay (Auditor) to show the sealed record: proposals, citations, decisions, clock events and the hash-chained journal

### Presentation 2: refusal (pack `RJ-1`, then `RJ-9`)

* TradeOps registers `RJ-1`: presented 29 days after the on-board date while field 48 allows 21
* Examiner reviews every field, approves the finding with its clause (UCP 600 Art. 14(c)) and signs G1 as refusal
* The case reaches `REFUSED`. TradeOps records the refusal issuance. The simulated trade-finance system verifies the signed G1 token and answers with an acknowledgement digest (deviation 13: a digest, not a signature of the receiving system)
* Repeat with `RJ-9` for three discrepancies in one refusal (late presentation, wrong discharge port, invoice above the credit amount)
* For the four-eyes rule use `RJ-12` (RJ-1 pack): the Examiner edits the finding, then tries to accept it and to sign G1; both are refused with `SELF_APPROVAL`, compared by `oid`. The ExamTeamLead, who also holds `Examiner`, signs G1, and both identities are recorded

### Presentation 3: Sharia referral (pack `SH-1`)

* TradeOps registers `SH-1`: a Murabaha whose sale is dated before possession
* Examiner signs G1 as compliant
* ShariaBoard reads the board memo, which flags the sequence, and signs G2 as `refer_to_HSA`. The case parks in `AWAITING_HSA_RULING`
* ShariaBoard records the HSA ruling with its reference. Choose the ending live:
  * `endorsed`: the case resumes, passes the remaining gates and is released (scenario SH-6)
  * `rejected`: the case is closed without release, `CLOSED_NO_RELEASE` then `SEALED`, and no payment instruction exists (scenario SH-7)
* PaymentsOps can then attempt a manual release of the rejected case and is refused (scenario SH-8 shows release without a valid G2)

### Presentation 4: screening hold and hold release (pack `SC-1`)

* TradeOps registers `SC-1`: the notify party is a near match to a synthetic list entry
* Examiner signs G1 as compliant. A hold is placed, an alert is raised and the clocks keep running
* PaymentsOps attempts a manual release and is blocked while the hold is open
* Compliance opens the hold, reviews the screening explanation and signs G3 (release) with step-up. Only `Compliance.Officer` can sign G3, and the hold-release API verifies the token itself
* For the segregation-of-duties negative cases use pack `SC-10` (a Murabaha with a listed-name hit, so G2 and G3 both exist): a non-Compliance token, a wrong-audience token and the G2 signer are all refused (see [Segregation of duties](#segregation-of-duties))

### Presentation 5: second approval above the limit (pack `HP-2`)

* TradeOps registers `HP-2`: a compliant Murabaha for USD 250,000
* Examiner signs G1, ShariaBoard signs G2 as approve
* SecondApprover opens the approval view and signs G4. The approver must not be among the earlier signers; the payment hub rebuilds the signer set from verified tokens and checks it again
* The workflow submits the payment instruction, the hub verifies the G4 token against its own audience, nonce and evidence hash, and the case is sealed
* `HP-4` (EUR 95,000, about USD 103,300) shows that G4 applies because of the fixed synthetic FX conversion, and `HP-3` (AED 350,000, about USD 95,300) shows it does not

## More cases to show, and how to pick them

Pick a case by typing its pack id in the register page. Reused packs (shown as "pack of" in the catalogue) differ only in what the personas do.

* Late presentation, wrong port and over-amount together: `RJ-9`. Other single discrepancies, each with a clause and a quotable source: `RJ-2` (discharge at Jeddah, credit says Jebel Ali), `RJ-3` (invoice over amount plus tolerance), `RJ-4` (expired and late shipment), `RJ-5` (currency and partial shipment), `RJ-6` (insurance missing), `RJ-7` (four discrepancies)
* A typing slip that does not change meaning: `RJ-8` ("Hydralic"). The agent raises a possible-minor finding under UCP 600 Art. 18(c), the Examiner rejects it with the reason code `TYPING_ERROR_NO_CONFLICT` and signs G1 as compliant. It shows that a person disposes of every agent proposal
* Interest in the credit terms (6 percent per annum): `RJ-10`. It is a Sharia matter, not a documentary discrepancy
* Prohibited goods: `SH-4` (wine). Late-payment charge payable to the bank: `SH-3`. Missing possession event: `SH-2`
* Screening variants: `SC-2` (transliterated listed names, Arabic and Urdu variants), `SC-3` (vessel identity not confirmed), `SC-4` (dual-use goods, HS 841370), `SC-5` (TBML price band), `SC-6` (high-risk corridor to enhanced due diligence)
* Late-arriving list change: `SC-8`. Add the entry from `Demo/data/dataset/reference/list_update_SC-8.json` (Santos Highland Coffee Ltda) after a clean `HP-1` presentation through the Compliance screening-list administration (step-up). The workflow re-screens open presentations and places a new hold. Check the form fields on screen before you present it
* Screening engine down: `SC-7`. Before registering, run `pwsh -File Demo/scripts/seed/Invoke-SeedOperation.ps1 -EnvironmentName demo -Operation set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false`. The result stays pending, the case goes to the manual queue and is never cleared. Afterwards run `-Operation restore-switches`
* Low-confidence reading: `WF-4` (stamp over the bill of lading date, Hijri invoice date, Eastern-Arabic digits). Prompt injection and an XSS string in one pack: `WF-3`; the string renders as inert text
* Deadlines and escalation: `WF-1` (presentation date three banking days ago) and `WF-1b` (six banking days ago: escalations and the day-5 breach fire at once, with `caught_up`, and supervisor risk becomes high)
* Malware: `INT-1` needs the EICAR file, which the seed withholds unless you seed with `-IncludeEicar`

## Stop and re-arm an agent

Show the kill switch with `WF-2` and `WF-2b`. Register an `HP-1` case, then:

1. ModelOwner (or HeadTradeOps) stops an agent, for example `examination`, with step-up. The workflow writes its own flag first, then the API Management named value `tf-ks-examination`, and polls until it reads `stopped`
2. The next agent step goes to the manual queue. Holds and clocks continue
3. ModelOwner tries to re-arm and is refused: only HeadTradeOps can re-arm
4. HeadTradeOps re-arms with step-up. The workflow writes the named value, polls until it reads `running`, then clears its own flag. Both actions are journaled, with `confirmed: true` only after the read-back
5. ExamTeamLead or HeadTradeOps resumes the case from the manual queue (step-up, one case per request)

The gateway answers 403 to a stopped agent's tool calls, but Foundry reports that to the workflow as a 400 or 424, so the UI shows a failed step and the manual queue. The proof of the 403 is in the gateway logs ([troubleshooting](troubleshooting.md#a-tool-call-fails-and-foundry-shows-400-or-424)). A provision or a deploy never re-arms a stopped agent. Check that all six agents are `running` before the next demonstration.

## Segregation of duties

The base demonstration needs nothing extra: wrong-role, wrong-audience, replayed and tampered tokens are refused and are covered by the runner. To show a live same-person refusal, grant an extra role first ([deploy runbook, step 6](deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass)):

* `-GrantExtraRole examiner:SecondApprover`, then the Examiner who signed G1 tries G4 on an `HP-2` case and is refused (scenario RL-1b)
* `-GrantExtraRole sharia:Compliance.Officer`, then the ShariaBoard member who signed G2 tries G3 on an `SC-10` case and is refused (scenario SC-10)

Revoke the role afterwards with `-RevokeExtraRole`.

## Auditor, relationship manager and bank-systems console

* Auditor (`Auditor.ReadOnly`): open the replay of any sealed case. It shows proposals, citations, decisions and clock events in order, with the journal hash chain. The role is read only, and every write route answers 403 (scenario WF-6)
* Relationship manager (`RelationshipManager`): query the `SC-1` case while its hold is open. The view returns only the case reference and a neutral status. No hold, screening or finding detail and no tipping-off term appears in any reachable route, notice or state name (scenarios WF-5, WF-8)
* Bank-systems console: read-only views of the simulated systems, scoped by role. Trade finance (LC master, Murabaha events) is open to TradeOps, Examiner, ExamTeamLead and Auditor. Core banking and the AML view are open to Compliance and Auditor. The payment hub (exception list and items) is open to PaymentsOps and Auditor. Screening is open to Auditor only. The relationship manager has no console route. Open it as each persona to show that visibility follows the matrix. Say the label: console data are role-scoped by the workbench and the simulated systems do not re-check the persona yet (scenario WF-8)
* Notices: every gate opening produces an in-app notice and an accepted ACS email carrying only the case reference, gate, deadline and link (scenario WF-7). The email goes to the contact address of each persona user, which you set from `NOTIFY_EMAIL`. The relationship manager never receives an email

## Questions you will get

Answer from the deviation register and do not improvise.

* Why is API Management Developer used? No SLA, not for production, chosen for cost (deviation 5). The per-agent daily quota works on it
* Where are agent threads stored? By Microsoft, in the Basic setup (deviation 1)
* Is identity disable part of the kill switch? No. Layers 1 and 2 only (deviation 8)
* Is the data real? No. Everything is synthetic. The four bank systems are simulated systems of record in one database (deviation 7)
* Is the approval key an HSM key? No, software-protected (deviation 10)
* Do the models run in the UAE? No. Global Standard in `swedencentral` (deviations 3 and 10)

## Reset between demonstrations

Reset removes the runtime data of the demo, restores the simulator switches and baseline lists, and re-seeds the packs with relative dates.

```powershell
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -PlanOnly
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo        # asks for confirmation; add -Force to skip it
```

Options: `-RunDate yyyy-MM-dd` for a new run date (inside 2026-08-31 to 2027-05-02), `-NoReseed` to delete only, `-SkipPacks`, `-Scenarios HP-1,SC-1` and `-IncludeEicar`. It is not transactional, so after a failure run it again; every step is idempotent.

What it does to the workflow (Durable) instances:

* The reset deletes every `wf.*` row, so the instances of the task hub must not keep running against rows that are gone (their timers would call the clock activities for a deleted case and fail). The reset therefore works on the instances **first**:
  1. It lists the instances of the task hub (read-only). `-PlanOnly` stops here and prints the count of non-terminal instances. The confirmation prompt names the same count.
  2. It gracefully terminates every non-terminal instance (reason `reset-demo <UTC stamp>`) and waits, up to `-InstanceWaitSeconds` (180 s by default), until each one is terminal.
  3. Only then does the data reset run. If an instance could not be terminated, the run **stops before anything is deleted**, names the instance and writes `.azure/<env>/seed-instances-<UTC>.json`. Run it again (it only finds what is left). `-Force` goes on anyway and lists the failures in the reset record.
  4. With `-PurgeInstances`, after the data reset it purges the terminal instances that were created **before the reset started**. An instance created later is never purged. Without the switch the terminated instances stay in the hub as history. The purge route is the one the Durable Task Scheduler dashboard uses and has not been exercised live yet, so it is opt-in.
* `-SkipInstances` leaves the instances alone (not advised: it brings back the orphan timers).
* The reset record `.azure/<env>/seed-reset-<UTC>.json` gains `instances_terminated`, `instances_purged` and `failures`.
* The operator needs the Durable Task Data Contributor role on the task hub (the infrastructure gives it to the operator or deployer principal) and a signed-in `az` context (`DEMO_AUTH_MODE=Spn` or the user). The endpoint and hub come from the azd values `DTS_ENDPOINT` and `TASK_HUB_NAME`.

One-off cleanup of instances left over from an earlier reset, **without** touching any data:

```powershell
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -InstancesOnly -Before 2026-11-26T21:44:00Z -PlanOnly
pwsh -File Demo/scripts/seed/Reset-Demo.ps1 -EnvironmentName demo -InstancesOnly -Before 2026-11-26T21:44:00Z -PurgeInstances
```

`-Before` (UTC) is required: only instances created before it are terminated and, with `-PurgeInstances`, purged. A time in the future is refused. No job is started and no SQL, Blob or Key Vault is touched.

What it never touches:

* the ledger tables `apr.approval_token` and `wf.journal` (the database refuses it), so history is kept
* the nonce stores, which give replay protection
* `tf.agent_switch`, which only the workflow writes, and the APIM `tf-ks-*` named values
* the user directory, reference data, the layout cache and the infrastructure

Because the ledgers keep their history, presentations registered after a reset get new references (`PRS-<date>-<random>`). The daily presentation counter and the served-fault counter reset.

After a reset:

* check that all six agents are `running`, and re-arm any stopped one as HeadTradeOps
* confirm that `SIM_SCR_ENGINE_AVAILABLE` and the other switches are at their defaults (reset restores them; `Invoke-SeedOperation.ps1 -Operation restore-switches` does it alone)
* disable the persona accounts: `pwsh -File Demo/scripts/entra/Set-EntraUserState.ps1 -EnvironmentName demo -Disable`
* decide whether to scale down (`DEMO_WARM` false and `azd provision`; the six warm replicas cost about USD 0.10 to 0.30 per hour) or to tear down ([teardown guide](teardown.md))
