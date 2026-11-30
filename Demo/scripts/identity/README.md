# Demo/scripts/identity: certificate service principal for unattended Azure and Entra automation

Settings: the bootstrap and the sign-in helpers read `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID` from your environment or the azd environment file (through `DemoSettings.ps1`) and stop with the `azd env set` command when one is missing. See [Demo/README.md](../../README.md#configuration-variables).

The inherited Azure Policies `sys.mfa-write` and `sys.mfa-delete` require MFA for **user** resource writes and deletes only; **service principals are unaffected**. So the demo's hooks, Entra scripts,
agent deployment and walking-skeleton harness can run without MFA prompts as one deployment identity, `tf-demo-deployer-<env>`.
`DEMO_AUTH_MODE=Interactive` (the default) keeps today's behaviour exactly.

| File | Purpose |
|---|---|
| `New-DeploymentPrincipal.ps1 -EnvironmentName <env>` | ONE-TIME bootstrap, interactive, as a Global Administrator (MFA once). `-PlanOnly` prints and changes nothing. Idempotent |
| `Remove-DeploymentPrincipal.ps1 -EnvironmentName <env>` | End of the demo: role assignments, directory role, service principal, app registration (also permanently), certificate, PEM. Refuses while `rg-cs22demo-<env>-sdc` exists |
| `DemoAuth.ps1` | The single auth helper (loaded by `entra/lib/EntraCommon.ps1`): mode, settings, `Connect-DemoSpn`, token claims, the Graph permission list, self-ownership |
| `lib/DeployerPrincipal.ps1` | Certificate and private-file helpers, app body, manifest, printed commands |
| `tests/Test-Identity.ps1` | `pwsh -NoProfile -File Demo/scripts/identity/tests/Test-Identity.ps1` (no Azure, no network) |

## Run it

```powershell
# once, as the Global Administrator (az login first; one MFA prompt)
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -PlanOnly
pwsh -File Demo/scripts/identity/New-DeploymentPrincipal.ps1 -EnvironmentName skel -AdoptExistingObjects   # -AdoptExistingObjects only if demo apps were created earlier by a user

# the script prints these (no secret in them); run them in the window that deploys. Read the values from the manifest, never from an old message: they change on rotation
$m = Get-Content Demo/.azure/skel/deployer-principal.manifest.json -Raw | ConvertFrom-Json
$clientId = $m.application.appId; $thumbprint = $m.certificate.thumbprint; $pem = $m.certificate.pemPath
$env:DEMO_AUTH_MODE = 'Spn'
$env:DEMO_DEPLOYER_CLIENT_ID = $clientId
$env:DEMO_DEPLOYER_CERT_THUMBPRINT = $thumbprint
az login --service-principal --username $clientId --certificate $pem --tenant <TENANT_ID> --allow-no-subscriptions
az account set --subscription <SUBSCRIPTION_ID>
azd auth login --client-id $clientId --client-certificate $pem --tenant-id <TENANT_ID>
azd env set AZURE_PRINCIPAL_TYPE ServicePrincipal -e demo   # any azd environment; the one principal tf-demo-deployer-skel is reused

# after a permission change or a rotation: az logout; azd auth logout; then the sign-in lines above again

# then, for example
pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -Phase Preflight
```

## What it creates and why this credential

* Application + service principal `tf-demo-deployer-<env>`, tag `cs22-demo-deployer:<env>` (deliberately NOT the demo marker `cs22-demo:<env>`, so the demo's own Entra removal can never delete its own identity).
* **Certificate only, no client secret ever.** Self-signed RSA (default 3072, minimum 2048), `-ValidityDays` default 30, only the PUBLIC key is uploaded.
* **Why a PEM file.** `az login --service-principal --certificate` and `azd auth login --client-certificate` read a PEM file that contains the private key; neither can sign with a non-exportable store key.
  A client assertion signed from the store and passed as `--federated-token` gives a session that cannot renew (about an hour). So the PEM lives under `%LOCALAPPDATA%\cs22-demo\deployer\<thumbprint>.pem`
  (outside the repository, ACL for the current user only, refused if it is inside a git working tree) and a **non-exportable** copy is imported into `Cert:\CurrentUser\My`. Graph REST, ARM REST and Python take
  their tokens from `az account get-access-token`, so they need nothing else. Trade-off: any process running as you can read the PEM; the short life and the removal script are the mitigation.
* **Azure:** Owner at subscription `<SUBSCRIPTION_ID>` (`AZURE_SUBSCRIPTION_ID`; `main.bicep` is subscription-scoped and creates the resource group, custom roles and role assignments).
* **Microsoft Graph application permissions** (admin-consented; resolved by name from the tenant's Graph service principal):

| Permission | Why |
|---|---|
| `Application.ReadWrite.OwnedBy` | create, update, delete the app registrations and service principals the deployer **owns** (app roles, identifier URIs, `appRoleAssignmentRequired`, tags); permanent delete of those from `deletedItems` |
| `Application.Read.All` | read what it does not own: name-clash and identifier-URI checks, managed-identity service principals, `appRoleAssignedTo`, marker discovery |
| `AppRoleAssignment.ReadWrite.All` | `Svc.*` and `Tools.*` to managed identities, persona roles to users |
| `User.ReadWrite.All` | create, update (`otherMails`, `accountEnabled`) and delete the 11 persona users |
| `User.DeleteRestore.All` | permanent delete of those users from `deletedItems` |
| `UserAuthenticationMethod.ReadWrite.All` | create and replace the Temporary Access Pass of the 11 persona users |
| `Policy.ReadWrite.AuthenticationMethod` | read and, only with `-AllowTapPolicyChange`, change the tenant TAP policy; restored at teardown |
| `Group.ReadWrite.All` | **(not named by the user, implied by the persona group)** create the group `tf-demo-personas` that scopes the TAP policy, manage its members, delete it at teardown |

  **Re-running on an existing principal** adds the permissions it does not hold yet (admin consent = the app role assignment by the signed-in Global Administrator) and removes none; `-PlanOnly` lists exactly what is added (read-only comparison with the principal's current assignments). The three TAP permissions are wider tenant-admin-level rights: [ADR-007 amendment 1](../../docs/adr/ADR-007-deployment-identity.md).

  `-EnablePasswordReset` adds `User-PasswordProfile.ReadWrite.All` **and** the User Administrator directory role (Entra requires both for an app-only password reset; only `-ResetPasswords` needs it).
  `-ExtraGraphRoles Directory.Read.All` is the fallback if the first run shows that adding the deployer as an owner of an object needs it. No other directory role is assigned.
* **Ownership.** `Application.ReadWrite.OwnedBy` reaches owned objects only. In Spn mode `Initialize-DemoEntraApp` makes the deployer an owner of every application and service principal it creates
  (`Confirm-DemoSelfOwnership`); `-AdoptExistingObjects` does the same, as the administrator, for objects recorded in `.azure/*/entra-objects.json` that a user created earlier.
* Everything is recorded in the gitignored `.azure/<env>/deployer-principal.manifest.json` (IDs, thumbprint, PEM path, never key material).

## What does not change

Persona users still sign gates interactively (`recorded-interactive`); gate-signing logic is untouched. Since then they sign in with a **Temporary Access Pass** (`New-EntraUsers.ps1 -IssueTap`), so no Conditional Access exclusion is needed.
`DEMO_AUTH_MODE=Spn` refuses a user or any other service principal; `Interactive` refuses a service principal (plan D17), as before.

## Rotation and the end

`New-DeploymentPrincipal.ps1 -EnvironmentName <env> -RotateCertificate` replaces the certificate: the application's key credentials are REPLACED by the new public key, so the old thumbprint stops working at once, and the old PEM and store copy are deleted. A **re-run without `-RotateCertificate`** (for example to add permissions) **reuses** the certificate when the manifest's PEM exists and matches, more than 7 days remain and Entra holds it (`Get-DeployerCertReuseDecision`; the script prints `Reusing the certificate` or `A NEW certificate is created because <cause>`). The principal of this repository is `tf-demo-deployer-skel`, run with `-EnvironmentName skel` and reused for the azd environment `demo`; `-EnvironmentName demo` would create a second one. At the very end, after `azd down`, the postdown hook and
`Remove-EntraObjects.ps1`: `Remove-DeploymentPrincipal.ps1 -EnvironmentName skel -Confirm:$false`, then `azd auth logout` if azd was signed in.
