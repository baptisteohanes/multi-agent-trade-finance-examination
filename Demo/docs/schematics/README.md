# Demo schematics

Six schematics for reading and presenting the demo (06 added in an earlier revision). Every schematic has an editable source (`.drawio` and/or `.mmd`) and an exported image. Nothing here is written into `the high-level design (not included in this repository)` or `the low-level design (not included in this repository)`; the icons in `icons/` are copies of the LLD icon set, and the visual style follows the HLD figures.

| # | Schematic | Editable source | Exported image |
|---|---|---|---|
| 01 | Logical and component view (8 Container Apps + 1 Function app, platform services, call paths) | [01-context-components.drawio](01-context-components.drawio), [01-context-components.mmd](01-context-components.mmd) | [SVG](01-context-components.svg), [PNG](01-context-components.png); Mermaid render [SVG](01-context-components.mermaid.svg) |
| 02 | Agent step, tool call and Entra auth chain (sequence) | [02-tool-call-auth-chain.mmd](02-tool-call-auth-chain.mmd) | [SVG](02-tool-call-auth-chain.mermaid.svg), [PNG](02-tool-call-auth-chain.mermaid.png) |
| 03 | Presentation workflow state machine: states, gates G1 to G4, `AWAITING_HSA_RULING` and resume, `CLOSED_NO_RELEASE`, overlays (including manual-queue resume), escalation and breach clocks, intake wait | [03-presentation-state-machine.drawio](03-presentation-state-machine.drawio), [03-presentation-state-machine.mmd](03-presentation-state-machine.mmd) | [SVG](03-presentation-state-machine.svg); Mermaid render [SVG](03-presentation-state-machine.mermaid.svg) |
| 04 | Deployment and resource view: one resource group in swedencentral, VNet with three subnets, five private endpoints and DNS zones for Storage, Key Vault and SQL, the `ops-runner` job, public services behind Entra ID | [04-deployment-resources.drawio](04-deployment-resources.drawio), [04-deployment-resources.mmd](04-deployment-resources.mmd) | [SVG](04-deployment-resources.svg); Mermaid render [SVG](04-deployment-resources.mermaid.svg) |
| 05 | Identity, app roles and trust: who may call, sign, verify, write the kill switch and administer SQL (`id-ops-runner`, job start by the deployment identity only: the MFA operator or the certificate service principal, ADR-007) | [05-identity-roles-trust.drawio](05-identity-roles-trust.drawio) (new), [05-identity-roles-trust.mmd](05-identity-roles-trust.mmd) | [SVG](05-identity-roles-trust.svg); Mermaid render [SVG](05-identity-roles-trust.mermaid.svg) |
| 06 **(new)** | Fabric Real-Time Intelligence overlay (**design only, opt-in, default off; [ADR-008](../adr/ADR-008-fabric-rti-integration.md) Proposed**): Goal 2 direct KQL, Goal 3 after-commit keyless publishing through Event Hubs, Goal 1 **conditional** (Branch A keyless, Branch B labelled SAS arrow), capacity with the window and the dead-man-switch suspend path, hook-created operator-only workspace, identities and roles, reported residue | [06-fabric-rti-flows.mmd](06-fabric-rti-flows.mmd) (Mermaid only, decision D17) | Mermaid render [SVG](06-fabric-rti-flows.mermaid.svg) |

Status: current design. The revision history of these schematics is kept in the authors' private records and is not published.

## Regenerating

The `.drawio` files are generated so that diffs stay reviewable; edit [src/gen_drawio.py](src/gen_drawio.py), not the XML.

```powershell
python Demo/docs/schematics/src/gen_drawio.py
$dx = "$env:LOCALAPPDATA\Programs\draw.io\draw.io.exe"   # draw.io desktop
foreach ($n in '01-context-components','03-presentation-state-machine','04-deployment-resources','05-identity-roles-trust') {
  & $dx -x -f png -s 2 -b 12 -o "Demo/docs/schematics/$n.png" "Demo/docs/schematics/$n.drawio"
  & $dx -x -f svg -b 12 -o "Demo/docs/schematics/$n.svg" "Demo/docs/schematics/$n.drawio"
}
```

Mermaid exports used `@mermaid-js/mermaid-cli` 11 with a local Chromium-based browser:

```powershell
npx -p @mermaid-js/mermaid-cli@11 mmdc -i Demo/docs/schematics/02-tool-call-auth-chain.mmd -o Demo/docs/schematics/02-tool-call-auth-chain.mermaid.svg -b white
# PNG: same command with -o <name>.mermaid.png -s 2 (an earlier revision re-rendered 01, 04 and 05; an earlier revision re-rendered 02, 04 and 05; an earlier revision re-rendered 03)
# an earlier revision used: npx -p @mermaid-js/mermaid-cli@11 mmdc -p <puppeteer.json with executablePath = local msedge.exe> -i … -o … -b white
# an earlier revision (06): $env:PUPPETEER_EXECUTABLE_PATH = <chrome-headless-shell.exe from npx @puppeteer/browsers install chrome-headless-shell@stable>; then the command above for 06-fabric-rti-flows (SVG, and PNG with -s 2)
```
