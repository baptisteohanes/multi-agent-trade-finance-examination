---
name: tf-case-summary
description: Write a short, role-neutral case summary for team leads with what waits for whom, blockers and a deadline-risk rating from the workflow's clocks, without customer or screening details. Use when the supervisor assistant summarises a case.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Trade Operations
  version: "1.1.0"
  applies-to: tf-supervisor
  requirements: ICC-02, AML-06, DAT-01, FR-WFL-11, NFR-PERF-01
  last-reviewed: 2026-11-16
---

# Case summary and deadline risk

## Summary format

- `headline`: at most 20 words: state, what is waiting and the risk level.
- `summary_markdown`: at most 120 words: where the case stands, what each pending gate or task waits for, and what blocks progress.
- `waiting_on`: each pending gate or task, the role that must act and since when.
- `blockers`: anything that stops progress, such as pending field reviews, a failed agent step or a missing document.
- `suggested_next_action`: one action for the team lead, phrased as a suggestion.

## Deadline-risk rating

Use only the clocks in `get_case_state`. Day 0 is the presentation day (UCP 600 art. 14(b)); the decision is due by the close of banking day 5, with escalations on days 2, 3 and 4. Apply the first row that matches:

| Rating | When |
| --- | --- |
| high | One banking day or less left and any gate pending; or banking day 4 reached with gate G1 pending; or an escalation at the highest level already sent |
| medium | Banking day 3 reached with any gate or field review pending; or an agent step failed or was sent to the manual queue |
| low | Anything else |

Give the reasons for the rating in plain words.

## Wording rules

- Role-neutral and factual. Use roles (examiner, Sharia board, Compliance, second approver), not people's names.
- No customer names, amounts, goods or vessel names.
- When gate G3 is pending, write "awaiting Compliance decision" and nothing more. Never use any term listed in guardrails/bl-tipping-off.json.
