# Security policy

## Scope and posture

This repository is a sandbox demonstration. It uses synthetic data only and is never intended for a production tenant, a production subscription or real customer, bank or payment data. Do not deploy it into a production environment.

The demo is not validated, not compliant and not production-ready. It comes with no warranty and no support commitment (see [LICENSE](LICENSE)).

## Reporting a vulnerability

Please report a suspected vulnerability privately and do not open a public issue.

* Preferred: a private security advisory at <PUBLIC-REPO-URL>/security/advisories
* Alternative: email <SECURITY-CONTACT>

Include what you found, the file or component, the steps to reproduce it and the impact you expect. Reports are handled on a best-effort basis; there is no service-level commitment and no bounty.

## What to report

* A secret, key or credential committed to the repository.
* A path through which the demo could expose data outside its sandbox tenant.
* A weakness in the approval-token, kill-switch or identity design that the documentation claims to be safe.

The known deviations from a production design are listed in `Demo/docs/architecture/deviations.md`; those are documented choices, not vulnerabilities.
