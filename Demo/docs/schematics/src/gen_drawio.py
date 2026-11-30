"""Generate the CS22 demo draw.io schematics (01 logical, 03 state machine, 04 deployment, 05 identity and trust).

Style follows the HLD figures (Segoe UI, #1F2430 text, blue groups, magenta human gates).
Icons are copies of the LLD icon set in ../icons and are embedded as data URIs so the
.drawio files are self-contained. Run from any folder:

    python Demo/docs/schematics/src/gen_drawio.py

Then export with draw.io desktop (see ../README.md).
"""
from __future__ import annotations

import base64
import html
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent
ICONS = OUT / "icons"

TEXT = "#1F2430"
MUTED = "#5F6473"
EDGE = "#3A3F4B"
FONT = "fontFamily=Segoe UI;"

BOX = ("rounded=1;arcSize=8;absoluteArcSize=1;whiteSpace=wrap;html=1;align=left;verticalAlign=middle;"
       "spacingLeft={sl};spacingRight=6;fillColor={fill};strokeColor={stroke};strokeWidth=2;" + FONT +
       "fontSize=12;fontColor=" + TEXT + ";")
GROUP = ("rounded=1;arcSize=6;absoluteArcSize=1;whiteSpace=wrap;html=1;align=left;verticalAlign=top;"
         "spacingLeft=10;spacingTop=6;fillColor={fill};strokeColor={stroke};strokeWidth=2;dashed={dashed};" + FONT +
         "fontSize=13;fontColor=" + TEXT + ";")
BADGE = ("rounded=1;arcSize=5;absoluteArcSize=1;whiteSpace=wrap;html=1;align=center;verticalAlign=middle;"
         "fillColor={fill};strokeColor=none;" + FONT + "fontSize=11;fontStyle=1;fontColor=#FFFFFF;")
NOTE = "text;html=1;whiteSpace=wrap;align=left;verticalAlign=top;" + FONT + "fontSize=12;fontColor=" + MUTED + ";"
TITLE = "text;html=1;whiteSpace=wrap;align=left;verticalAlign=middle;" + FONT + "fontSize=18;fontStyle=1;fontColor=#1A1A7A;"


def icon_uri(name: str) -> str:
    data = base64.b64encode((ICONS / f"{name}.svg").read_bytes()).decode("ascii")
    return f"data:image/svg+xml,{data}"


class Diagram:
    def __init__(self, diagram_id: str, name: str, width: int, height: int):
        self.id, self.name, self.w, self.h = diagram_id, name, width, height
        self.cells: list[str] = []
        self.n = 0

    def _id(self, hint: str) -> str:
        self.n += 1
        return f"{self.id}-{hint}-{self.n}"

    def _vertex(self, value: str, style: str, x: float, y: float, w: float, h: float, hint: str = "v") -> str:
        cid = self._id(hint)
        self.cells.append(
            f'<mxCell id="{cid}" value="{html.escape(value, quote=True)}" style="{style}" vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry" /></mxCell>')
        return cid

    def title(self, text: str, x=20, y=8, w=1200, h=34):
        return self._vertex(text, TITLE, x, y, w, h, "title")

    def note(self, text: str, x, y, w, h):
        return self._vertex(text, NOTE, x, y, w, h, "note")

    def group(self, label: str, x, y, w, h, fill="#E4EFFB", stroke="#1F7BD1", dashed=0, icon: str | None = None):
        gid = self._vertex(f"<b>{label}</b>", GROUP.format(fill=fill, stroke=stroke, dashed=dashed)
                           + ("spacingLeft=34;" if icon else ""), x, y, w, h, "grp")
        if icon:
            self.icon(icon, x + 8, y + 6, 22)
        return gid

    def box(self, name: str, sub: str = "", x=0, y=0, w=220, h=70, icon: str | None = None,
            fill="#FFFFFF", stroke="#8E93A6", bold_color="#1A1A7A"):
        sl = 46 if icon else 8
        label = f'<b style="color:{bold_color}">{name}</b>'
        if sub:
            label += f'<br><span style="font-size:11px;color:{MUTED}">{sub}</span>'
        bid = self._vertex(label, BOX.format(sl=sl, fill=fill, stroke=stroke), x, y, w, h, "box")
        if icon:
            self.icon(icon, x + 8, y + (h - 30) / 2, 30)
        return bid

    def state(self, name: str, sub: str, x, y, w=190, h=66, fill="#EEF0FB", stroke="#1F1FA8", color="#1A1A7A"):
        label = f'<b style="color:{color}">{name}</b>'
        if sub:
            label += f'<br><span style="font-size:11px;color:{MUTED}">{sub}</span>'
        style = BOX.format(sl=8, fill=fill, stroke=stroke).replace("align=left", "align=center")
        return self._vertex(label, style, x, y, w, h, "st")

    def badge(self, text: str, x, y, w=44, h=22, fill="#A8199A"):
        return self._vertex(text, BADGE.format(fill=fill), x, y, w, h, "badge")

    def icon(self, name: str, x, y, size=30):
        return self._vertex("", f"shape=image;html=1;verticalLabelPosition=bottom;aspect=fixed;imageAspect=0;image={icon_uri(name)};",
                            x, y, size, size, "icon")

    def dot(self, x, y, size=18, fill=TEXT):
        return self._vertex("", f"ellipse;fillColor={fill};strokeColor={fill};", x, y, size, size, "dot")

    def edge(self, src: str, tgt: str, label: str = "", points: list[tuple[float, float]] | None = None,
             dashed=False, color=EDGE, exit_=None, entry=None, width=2, end_arrow="block"):
        cid = self._id("e")
        end_fill = 1 if end_arrow == "block" else 0
        style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow={end_arrow};endFill={end_fill};endSize=8;strokeWidth={width};"
                 f"strokeColor={color};" + FONT + f"fontSize=11;fontColor={TEXT};labelBackgroundColor=#FFFFFF;")
        if dashed:
            style += "dashed=1;"
        if exit_:
            style += f"exitX={exit_[0]};exitY={exit_[1]};exitDx=0;exitDy=0;"
        if entry:
            style += f"entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;"
        pts = ""
        if points:
            pts = '<Array as="points">' + "".join(f'<mxPoint x="{px}" y="{py}" />' for px, py in points) + "</Array>"
        self.cells.append(
            f'<mxCell id="{cid}" value="{html.escape(label, quote=True)}" style="{style}" edge="1" parent="1" source="{src}" target="{tgt}">'
            f'<mxGeometry relative="1" as="geometry">{pts}</mxGeometry></mxCell>')
        return cid

    def xml(self) -> str:
        body = "\n        ".join(self.cells)
        return (
            '<mxfile host="drawio" agent="CS22 demo gen_drawio.py" version="24.0.0" type="device">\n'
            f'  <diagram id="{self.id}" name="{html.escape(self.name)}">\n'
            f'    <mxGraphModel dx="{self.w}" dy="{self.h}" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" '
            f'fold="1" page="1" pageScale="1" pageWidth="{self.w}" pageHeight="{self.h}" background="#FFFFFF" math="0" shadow="0">\n'
            '      <root>\n        <mxCell id="0" />\n        <mxCell id="1" parent="0" />\n'
            f'        <mxCell id="{self.id}-bg" value="" style="rounded=0;fillColor=#FFFFFF;strokeColor=none;" vertex="1" parent="1">'
            f'<mxGeometry x="0" y="0" width="{self.w}" height="{self.h}" as="geometry" /></mxCell>\n'
            f"        {body}\n      </root>\n    </mxGraphModel>\n  </diagram>\n</mxfile>\n")

    def save(self, filename: str):
        (OUT / filename).write_text(self.xml(), encoding="utf-8")
        print("wrote", OUT / filename)


def fig01() -> None:
    d = Diagram("s01", "01 Logical and component view", 2000, 880)
    d.title("CS22 demo · logical and component view (8 Container Apps + 1 Function app, one resource group, swedencentral)")
    users = d.box("11 personas", "browser, Entra sign-in, step-up for signing", 20, 120, 180, 90, "users")
    d.box("Entra ID", "3 app registrations, 11 users (created by script)", 20, 300, 180, 90, "entra_id")
    d.group("Resource group rg-cs22demo-&lt;env&gt;-sdc · SQL, Storage, Key Vault private (endpoints in a VNet) · other endpoints public with Entra ID + managed identity · no keys", 240, 40, 1750, 830,
            fill="#FAFBFE", stroke="#8E93A6", dashed=1)
    wb = d.box("workbench", "SPA + API · role projections, console, replay, stop", 300, 120, 240, 90, "aca_env")
    appr = d.box("approval-service", "SoD checks · ES256 signing via Key Vault", 300, 300, 240, 90, "aca_env")
    kv = d.box("Key Vault", "private endpoint · tf-approval-signing (EC P-256, software)", 300, 480, 240, 90, "key_vault")
    wf = d.box("workflow", "Flex + Durable Task Scheduler · states, gates, clocks · kill-switch writer", 650, 120, 250, 90, "function")
    d.group("Foundry account (AIServices)", 1010, 96, 300, 320, fill="#EEF0FB", stroke="#1F1FA8", icon="foundry")
    agents = d.box("6 projects, 1 agent each", "extraction · examination · sharia · screening · release · supervisor", 1025, 136, 270, 80, "foundry")
    d.box("gpt-5.1 Global Standard", "gpt-51-general · gpt-51-exam", 1025, 228, 270, 66, "openai")
    di = d.box("Document Intelligence", "layout · Content Safety (Prompt Shields, PR-06 pass)", 1025, 306, 270, 80, "doc_intel")
    apim = d.box("API Management Developer", "8 MCP servers · token, oid allow-list, tf-ks-*", 1420, 120, 250, 90, "apim")
    ad = d.box("mcp-adapters", "21 tools · citations, Murabaha sequence, rulebook, case state", 1420, 300, 250, 90, "aca_env")
    docs = d.box("docs-service", "ClamAV · SHA-256 · layout cache · extraction store", 1420, 480, 250, 90, "aca_env")
    sims = d.group("Simulated bank systems", 1735, 84, 245, 520, fill="#F1F2F4", stroke="#6E7280")
    d.box("sim-trade-finance", "LC, Murabaha, fees, refusal intake", 1745, 120, 225, 80, "bank")
    d.box("sim-core-banking", "holds, hold release, AML", 1745, 230, 225, 80, "bank")
    d.box("sim-screening", "lists, TBML, goods", 1745, 340, 225, 80, "bank")
    pay = d.box("sim-payment-hub", "verifies payment tokens, re-screens", 1745, 450, 225, 80, "bank")
    acs = d.box("ACS Email", "Azure-managed domain · notices", 650, 720, 250, 80, "monitor")
    d.box("Azure SQL serverless", "private endpoint · schema per system · own user per identity", 1010, 720, 300, 80, "sql")
    st = d.box("Storage", "private endpoints · docs · layout · evidence · exports", 1420, 720, 250, 80, "storage")
    d.box("Log Analytics + App Insights", "1 GB/day cap · Foundry tracing", 1735, 720, 245, 80, "law")

    d.edge(users, wb, "sign in")
    d.edge(wb, appr, "sign (forwarded user token)")
    d.edge(appr, kv, "sign (Crypto User)")
    d.edge(wb, wf, "start · events · stop")
    d.edge(wf, appr, "open gates", points=[(712, 345)], exit_=(0.25, 1), entry=(1, 0.5))
    d.edge(wf, agents, "Responses")
    d.edge(agents, apim, "MCP · project MI")
    d.edge(apim, ad, "id-apim · Svc.Apim")
    d.edge(ad, sims, "tools", exit_=(1, 0.5), entry=(0, 0.5))
    d.edge(ad, docs, "layout, save extraction")
    d.edge(docs, di, "layout, shields", points=[(1160, 525)], exit_=(0, 0.5), entry=(0.5, 1))
    d.edge(wb, docs, "uploads, field review", points=[(590, 195), (590, 630), (1557, 630)], exit_=(1, 0.83), entry=(0.55, 1))
    d.edge(wf, sims, "refusal intake, hold release", points=[(837, 70), (1857, 70)], exit_=(0.75, 0), entry=(0.5, 0))
    d.edge(wf, apim, "writes tf-ks-* (kill switch)", points=[(712, 52), (1545, 52)], exit_=(0.25, 0), entry=(0.5, 0), color="#A8199A")
    d.edge(pay, kv, "verify (keys/read)", points=[(1712, 490), (1712, 670), (420, 670)], exit_=(0, 0.5), entry=(0.5, 1), dashed=True)
    d.edge(wf, acs, "notices", exit_=(0.62, 1), entry=(0.62, 0))
    d.edge(docs, st, "", exit_=(0.75, 1), entry=(0.75, 0))
    d.note("Every service connects to SQL with its own managed identity and schema; cross-system reads are labelled demo shortcuts "
           "(interfaces §10.3). Easy Auth on every app except the workbench. Magenta = control-plane write by the single kill-switch writer.",
           20, 420, 190, 280)
    d.save("01-context-components.drawio")


def fig03() -> None:
    d = Diagram("s03", "03 Presentation workflow state machine", 1840, 880)
    d.title("CS22 demo · one presentation through the workflow: states, gates G1 to G4, HSA referral and resume, overlays, clocks")
    d.note("Agents only propose. Deterministic code and signed human decisions (magenta) drive every transition. "
           "Instance ID = presentation_ref. Each gate token is verified by the system that acts on it.", 20, 46, 900, 40)
    start = d.dot(14, 215)
    rec = d.state("RECEIVED", "awaiting documents · clocks run · uploads scanned, SHA-256", 60, 190, w=180)
    ext = d.state("EXTRACTED", "layout, Prompt Shields, extraction agent proposed", 330, 190, w=180)
    ue = d.state("UNDER_EXAMINATION", "examination · Sharia · screening", 600, 190, w=190)
    ad = d.state("AWAITING_DECISIONS", "findings, memo, screening ready", 880, 190, w=190)
    cl = d.state("CLEARED", "all required gates signed", 1180, 190, w=170)
    rel = d.state("RELEASED", "payment instruction accepted", 1440, 190, w=160)
    seal = d.state("SEALED", "decision record sealed", 1660, 190, w=160, fill="#1F2430", stroke="#1F2430", color="#FFFFFF")
    ref = d.state("REFUSED", "refusal package via intake", 600, 430, w=190)
    hsa = d.state("AWAITING_HSA_RULING", "parked · settlement blocked · clocks run", 1050, 430, w=240)
    cnr = d.state("CLOSED_NO_RELEASE", "no payment instruction", 1400, 430, w=200, fill="#F1F2F4", stroke="#6E7280")

    d.edge(start, rec)
    d.edge(rec, ext, "intake_complete")
    d.edge(ext, ue, "all fields reviewed")
    d.edge(ue, ad, "code checks")
    d.edge(ad, cl, "")
    d.edge(cl, rel, "hub verifies")
    d.edge(rel, seal, "")
    d.note("<b>Intake</b>: the case waits in RECEIVED until <i>intake_complete</i> (TradeOps "
           "&quot;Submit for examination&quot;, or the last pack document with complete_intake). Nothing is analysed before; "
           "the clocks already run. Next escalation first: MANUAL_QUEUE (INTAKE_NOT_COMPLETED), still waiting.",
           20, 290, 540, 90)
    d.note("Hub refuses (quote expired, hold, re-screen hit): PaymentsOps releases by hand, then "
           "<i>payment_manually_released</i>; the workflow re-reads the hub before RELEASED.",
           1360, 275, 330, 70)
    d.edge(ad, ref, "refusal (aud notice)", points=[(918, 340), (695, 340)], exit_=(0.2, 1), entry=(0.5, 0))
    d.edge(ad, hsa, "refer_to_HSA", points=[(1022, 350), (1150, 350)], exit_=(0.75, 1), entry=(0.42, 0))
    d.edge(hsa, ad, "endorsed + hsa_reference", points=[(975, 470)], exit_=(0, 0.6), entry=(0.5, 1), color="#1F7BD1")
    d.edge(hsa, cnr, "rejected")
    d.edge(ref, seal, "issuance recorded", points=[(695, 580), (1770, 580)], exit_=(0.5, 1), entry=(0.7, 1))
    d.edge(cnr, seal, "", points=[(1500, 370), (1705, 370)], exit_=(0.5, 0), entry=(0.28, 1))

    d.badge("G1", 790, 312)
    d.badge("G2", 1100, 322)
    d.badge("HSA", 990, 500)
    d.badge("HSA", 1320, 420)
    d.badge("G1", 1082, 166)
    d.badge("G2*", 1129, 166)
    d.badge("G3*", 1082, 260)
    d.badge("G4*", 1129, 260)
    d.note("* G2 only for Murabaha · G3 only if a hold is open (Compliance.Officer releases) · "
           "G4 only if the USD equivalent &gt; 100,000 (approver not among earlier signers). "
           "No G3 decision = the hold stays and payment stays blocked.", 1080, 96, 740, 60)

    d.group("Overlays (any open state; clocks and holds keep running)", 20, 630, 800, 220, fill="#FAFBFE", stroke="#8E93A6")
    d.state("HOLD", "potential match · hold placed by workflow-approved tool · 24 h freeze and 5-working-day EOCN clocks", 40, 680, 240, 140,
            fill="#FFFFFF", stroke="#A8199A")
    d.state("STOPPED", "kill switch: ModelOwner or HeadTradeOps stop, HeadTradeOps re-arm, step-up, journaled", 300, 680, 240, 140,
            fill="#FFFFFF", stroke="#A8199A")
    d.state("MANUAL_QUEUE", "failed step · stopped agent · engine unavailable · refusal intake failure · filter hit · "
            "intake not completed · G4 re-open limit (TF_G4_MAX_REOPENS)<br>manual_resume: ExamTeamLead or HeadTradeOps, "
            "step-up, at most TF_MANUAL_RESUME_MAX; only the failed step runs again", 560, 672, 240, 170,
            fill="#FFFFFF", stroke="#6E7280")

    d.group("Banking-day clocks (Dubai calendar, Sat-Sun weekend; no demo clock)", 850, 630, 970, 220, fill="#E4EFFB", stroke="#1F7BD1")
    labels = ["Day 0\npresented", "Day 1", "Day 2\n09:00 escalate", "Day 3\n09:00 escalate", "Day 4\n09:00 escalate", "Day 5\n17:00 issue_by"]
    for i, lab in enumerate(labels):
        x = 880 + i * 155
        fill = "#0B6BC8" if 2 <= i <= 4 else ("#A8199A" if i == 5 else "#6E7280")
        d.badge(lab.replace("\n", "<br>"), x, 680, 140, 44, fill=fill)
    d.note("On start the orchestrator fires every instant already past (event caught_up: true), then chains durable timers of at most 5 days. "
           "Day-5 breach is a recorded event that sets supervisor risk high. handoff_target_by = issue_by - 4 h. "
           "Freeze (24 h) and EOCN (5 working days) clocks start at a potential match and are never paused.",
           880, 740, 920, 90)
    d.save("03-presentation-state-machine.drawio")


def fig04() -> None:
    o = 34  # vertical offset that opens a routing channel under the resource-group label
    d = Diagram("s04", "04 Deployment and resource view", 1880, 960 + o)
    d.title("CS22 demo · deployment view: private data stores in a VNet, public services behind Entra ID and managed identity")
    users = d.box("Browsers", "11 personas · HTTPS", 20, 161 + o, 180, 70, "users")
    op = d.box("Deployer (SPN or MFA)", "cert SPN (ADR-007) or operator · azd up / down · hooks · Invoke-OpsRunner", 20, 330 + o, 180, 76, "globe")
    d.box("Entra ID tenant", "3 app registrations, 11 users · created by script, removed by object ID", 20, 500 + o, 180, 110, "entra_id")
    d.group("Subscription (sandbox) · MG policies: Modify forces public access off on Storage, KV, SQL · MFA on user write and delete",
            215, 40, 1660, 900 + o, fill="#FFFFFF", stroke="#6E7280", dashed=1, icon="subscription")
    rg = d.group("rg-cs22demo-&lt;env&gt;-sdc · swedencentral", 235, 76, 1630, 844 + o, fill="#FAFBFE", stroke="#8E93A6")

    # VNet and subnets
    d.group("vnet-cs22demo-&lt;env&gt; · 10.60.0.0/22 · Azure DNS + linked private zones", 255, 120 + o, 1000, 640,
            fill="#F3F8FD", stroke="#0B6BC8", icon="vnet")
    d.group("snet-cae 10.60.0.0/24 · delegated Microsoft.App/environments · nsg-cae (443/80 in) · "
            "Container Apps env, Consumption only, external ingress", 270, 160 + o, 650, 440, fill="#E4EFFB", stroke="#1F7BD1", icon="subnet")
    apps = [("ca-workbench", "SPA + API · no Easy Auth (in-code)"), ("ca-mcp-adapters", "Easy Auth: id-apim only"),
            ("ca-approval-service", "Easy Auth: workbench, workflow"), ("ca-docs-service", "+ ClamAV sidecar ≥ 2 GiB"),
            ("ca-sim-trade-finance", "Easy Auth"), ("ca-sim-core-banking", "Easy Auth"),
            ("ca-sim-screening", "Easy Auth"), ("ca-sim-payment-hub", "Easy Auth")]
    ids = {}
    for i, (n, s) in enumerate(apps):
        x = 285 + (i % 2) * 315
        y = 210 + o + (i // 2) * 78
        ids[n] = d.box(n, s, x, y, 300, 66, "aca_env")
    job = d.box("job-ops-runner (Container Apps Job)", "manual trigger · no ingress · id-ops-runner = SQL admin · "
                "schema, sql-users, seed, reset, sync, sql-ping, blob-put", 285, 526 + o, 615, 62, "aca_env",
                stroke="#A8199A", bold_color="#A8199A")
    d.group("snet-func 10.60.1.0/26 · delegated · nsg-func", 935, 160 + o, 305, 170, fill="#E4EFFB", stroke="#1F7BD1", icon="subnet")
    func = d.box("func-cs22demo-wf", "Flex FC1 · VNet-integrated · public inbound + Easy Auth · always-ready 0 · max 4",
                 950, 210 + o, 275, 100, "function")
    pe_grp = d.group("snet-pe 10.60.1.64/27 · nsg-pe", 935, 345 + o, 305, 355, fill="#E4EFFB", stroke="#1F7BD1", icon="subnet")
    for i, (n, s) in enumerate([("pe-st-blob", "storage · blob"), ("pe-st-queue", "storage · queue"), ("pe-st-table", "storage · table"),
                                ("pe-kv", "key vault · vault"), ("pe-sql", "sql · sqlServer")]):
        d.box(n, s, 950, 385 + o + i * 62, 275, 54, "private_endpoint")
    d.box("Egress", "defaultOutboundAccess = true (PR-11 proven) · no NAT gateway (natGateway=false, contingency only)",
          270, 615 + o, 650, 56, "globe", fill="#FFFFFF", stroke="#8E93A6")
    d.note("10.60.2.0/24 reserved for the follow-up VNet-injected APIM (ADR-006 Option D). Delegated subnets are released only "
           "after the Function app and the environment are deleted (teardown item 10).", 270, 710 + o, 960, 44)

    # Public services
    d.group("Public, Entra ID + managed identity (local auth off)", 1270, 120 + o, 580, 300, fill="#FFFFFF", stroke="#6E7280")
    apim = d.box("APIM Developer ×1, not injected", "8 MCP servers · quota-by-key · tf-ks-* by hook only · no SLA",
                 1285, 160 + o, 255, 90, "apim")
    fdy = d.box("Foundry aif-cs22demo (AIServices)", "6 projects (system MI) · gpt-5.1 GlobalStandard ×2 (500K TPM general, 250K exam) · guardrails · DI, Content Safety",
                1580, 160 + o, 255, 90, "foundry")
    d.box("ACS + Email service", "Azure-managed domain · Europe", 1285, 262 + o, 255, 64, "monitor")
    d.box("Durable Task Scheduler", "Consumption · th-presentations", 1580, 262 + o, 255, 64, "workflow")
    d.box("ACR Basic", "admin off · anonymous off · AcrPull by MI", 1285, 338 + o, 255, 64, "acr")
    d.box("rg-…-sdc-cae (platform)", "Container Apps infrastructure group: load balancer, public IP", 1580, 338 + o, 255, 64, "aca_env",
          fill="#F1F2F4", stroke="#6E7280")

    # Private data
    data = d.group("Private data · publicNetworkAccess Disabled · reachable only from the VNet", 1270, 435 + o, 580, 325,
                   fill="#FBEAF8", stroke="#A8199A")
    d.box("SQL Entra-only · sqldb-tfdemo", "GP_S_Gen5 · 0.5-2 vCore · auto-pause 60 · no firewall rule · admin id-ops-runner",
          1285, 475 + o, 255, 90, "sql")
    d.box("st…demo (one account)", "data containers + Functions host containers · shared key off", 1580, 475 + o, 255, 90, "storage")
    d.box("Key Vault Standard (RBAC)", "key tf-approval-signing (ARM-created) · no secrets", 1285, 580 + o, 255, 80, "key_vault")
    d.box("5 private DNS zones", "privatelink.blob / .queue / .table.core.windows.net · privatelink.vaultcore.azure.net · "
          "privatelink.database.windows.net · linked to the VNet, zone groups", 1580, 580 + o, 255, 160, "dns_zone")

    # Monitoring, governance and identity
    d.group("Monitoring, governance and identity", 255, 780 + o, 1595, 125, fill="#F1F2F4", stroke="#6E7280")
    for i, (n, s, ic) in enumerate([("Log Analytics", "PerGB2018 · 30 d · 1 GB/day cap", "law"),
                                    ("Application Insights", "services, APIM, Foundry tracing, job output", "appinsights"),
                                    ("Budget USD 300 / month", "alerts 50 · 80 · 100 % · forecast 100 %", "policy"),
                                    ("11 user-assigned identities", "8 apps, workflow, APIM, ops-runner", "entra_id"),
                                    ("Custom roles", "tf-key-public-reader · tf-killswitch-writer", "policy")]):
        d.box(n, s, 270 + i * 315, 810 + o, 300, 78, ic)

    # Edges (routing channel y 104 to 150 under the resource-group label)
    d.edge(users, ids["ca-workbench"], "HTTPS + token", exit_=(1, 0.5), entry=(0, 0.5))
    d.edge(op, rg, "ARM, azd, job start", dashed=True, exit_=(1, 0.3), entry=(0, 0.3), color="#6E7280")
    d.edge(op, data, "operator data plane refused", points=[(226, 387 + o), (226, 108), (1858, 108), (1858, 597 + o)],
           exit_=(1, 0.75), entry=(1, 0.5), dashed=True, color="#C0392B", end_arrow="cross")
    d.edge(fdy, apim, "MCP", exit_=(0, 0.5), entry=(1, 0.5))
    d.edge(apim, ids["ca-mcp-adapters"], "external FQDN · id-apim", points=[(1262, 205 + o), (1262, 136), (750, 136)],
           exit_=(0, 0.5), entry=(0.5, 0))
    d.edge(func, fdy, "Responses (egress)", points=[(1250, 230 + o), (1250, 122), (1784, 122)], exit_=(1, 0.2), entry=(0.8, 0))
    d.edge(job, pe_grp, "SQL, Blob via PE", exit_=(1, 0.5), entry=(0, 0.59))
    d.edge(func, pe_grp, "host storage, SQL, KV", exit_=(0.5, 1), entry=(0.5, 0))
    d.edge(pe_grp, data, "privatelink", exit_=(1, 0.6), entry=(0, 0.39), color="#A8199A")
    d.note("Tags on the group and every resource: workload=cs22-demo · data=synthetic-only · teardown=azd-down · azd-env-name.",
           20, 640 + o, 185, 80)
    d.note("Not deployed: hub-spoke, Firewall, App Gateway, WAF, PIM, VNet-injected APIM, private endpoints for ACR, ACS, DTS, APIM "
           "(and Foundry unless foundryPrivateEndpoint), AI Search, Cosmos DB, PTUs, Dedicated profiles, DTS Dedicated, jump VM.",
           20, 730 + o, 185, 200)
    d.save("04-deployment-resources.drawio")


def fig05() -> None:
    d = Diagram("s05", "05 Identity, app roles and trust", 1700, 960)
    d.title("CS22 demo · identity, app roles and trust: who may call, sign, verify, write the kill switch and administer SQL")
    d.group("Demo users (no Azure RBAC)", 20, 60, 220, 220, fill="#F1F2F4", stroke="#6E7280")
    users = d.box("11 persona users", "tradeops · examiner · examlead (+Examiner) · headops · sharia · compliance · approver2 · "
                  "payments · auditor · rm · modelowner", 30, 100, 200, 160, "users")
    d.group("Entra app registrations (token v2, appRoleAssignmentRequired)", 270, 60, 330, 420, fill="#EEF0FB", stroke="#1F1FA8", icon="entra_id")
    r1 = d.box("tf-workbench-demo", "11 persona roles (User only)", 285, 105, 300, 90, "entra_id")
    r2 = d.box("tf-agent-tools-demo", "Tools.Extraction … Tools.Supervisor (Application only)", 285, 225, 300, 90, "entra_id")
    r3 = d.box("tf-platform-demo", "Svc.Apim · Svc.Adapters · Svc.Workflow · Svc.Workbench · Svc.BankSystems · Svc.Approval · Svc.Docs",
               285, 345, 300, 110, "entra_id")
    d.group("Foundry project identities (system MI)", 640, 60, 300, 140, fill="#EEF0FB", stroke="#1F1FA8", icon="foundry")
    pmi = d.box("6 × proj-tf-&lt;agent&gt; MI", "one Tools.&lt;Agent&gt; role each · oid on the APIM allow-list", 655, 100, 270, 80, "foundry")
    svc = d.group("User-assigned identities (11)", 640, 215, 300, 600, fill="#E4EFFB", stroke="#1F7BD1", icon="entra_id")
    rows = [("id-apim", "Svc.Apim"), ("id-mcp-adapters", "Svc.Adapters"), ("id-workflow", "Svc.Workflow · verifier · kill-switch writer"),
            ("id-workbench", "Svc.Workbench · no APIM role"), ("id-sim-* (4)", "Svc.BankSystems · tf, cbs, pay verify"),
            ("id-approval-service", "the only signer"), ("id-docs-service", "Svc.Docs"),
            ("id-ops-runner", "SQL admin · no app role, no Graph, no KV")]
    s = {}
    for i, (n, sub) in enumerate(rows):
        s[n] = d.box(n, sub, 655, 255 + i * 68, 270, 58, "entra_id",
                     stroke="#A8199A" if n in ("id-approval-service", "id-ops-runner", "id-workflow") else "#8E93A6")
    gw = d.box("APIM gateway policy (public, not injected)", "validate-azure-ad-token · Tools.&lt;Agent&gt; · oid allow-list · "
               "reads tf-ks-* · quota-by-key", 1020, 100, 320, 80, "apim")
    d.group("Trust anchors · Key Vault, SQL and Storage are private (reachable only from the VNet)", 1000, 355, 680, 590,
            fill="#FAFBFE", stroke="#8E93A6")
    ks = d.box("APIM named values tf-ks-&lt;agent&gt; (6)", "create-if-absent hook · custom role tf-killswitch-writer (scope: the six values)",
               1020, 385, 320, 110, "apim")
    key = d.box("Key Vault key tf-approval-signing", "private endpoint · EC P-256 software · ARM-created · 403 on sign for verifiers",
                1020, 540, 320, 110, "key_vault", stroke="#A8199A")
    sql = d.box("SQL contained users", "created by SID (TYPE = E) by the job · each app: own schema + labelled read-only grants",
                1020, 690, 280, 110, "sql", stroke="#A8199A")
    opr = d.box("Deployer: cert SPN or MFA operator", "ADR-007: Owner + Graph app permissions (SPN) · starts jobs/start, unattended for the SPN · no data-plane role · no stored secret", 1390, 540, 270, 90, "globe")
    job = d.box("job-ops-runner", "manual · no ingress · runs as id-ops-runner", 1390, 700, 270, 80, "aca_env", stroke="#A8199A")
    blob = d.box("Storage containers", "container-scoped roles · scenario-packs and layout written by the job", 1390, 845, 270, 80, "storage")

    d.edge(users, r1, "persona roles", exit_=(1, 0.3), entry=(0, 0.5))
    d.edge(pmi, r2, "Tools.* role", exit_=(0, 0.5), entry=(1, 0.5), points=[(620, 140), (620, 270)])
    d.edge(svc, r3, "Svc.* roles", exit_=(0, 0.3), entry=(1, 0.5))
    d.edge(pmi, gw, "MCP call", exit_=(1, 0.5), entry=(0, 0.5))
    d.edge(s["id-workflow"], ks, "WRITE", exit_=(1, 0.4), entry=(0, 0.3), color="#A8199A", width=3)
    d.edge(s["id-workbench"], ks, "no APIM role", exit_=(1, 0.5), entry=(0, 0.94), dashed=True, color="#C0392B", end_arrow="cross")
    d.edge(s["id-sim-* (4)"], key, "keys/read (verify)", exit_=(1, 0.5), entry=(0, 0.15), dashed=True)
    d.edge(s["id-workflow"], key, "", points=[(975, 437), (975, 556)], exit_=(1, 0.8), entry=(0, 0.15), dashed=True)
    d.edge(s["id-approval-service"], key, "SIGN", exit_=(1, 0.5), entry=(0, 0.75), color="#A8199A", width=3)
    d.edge(s["id-ops-runner"], sql, "SQL admin", exit_=(1, 0.5), entry=(0, 0.64), color="#A8199A", width=3)
    d.edge(opr, job, "jobs/start", exit_=(0.5, 1), entry=(0.5, 0))
    d.edge(job, sql, "schema, users", exit_=(0, 0.5), entry=(1, 0.45))
    d.edge(job, blob, "blob-put", exit_=(0.7, 1), entry=(0.7, 0))
    d.edge(job, s["id-ops-runner"], "runs as", points=[(1471, 820), (790, 820)], exit_=(0.3, 1), entry=(0.5, 1), dashed=True)
    d.note("Magenta = the three privileged paths (sign, kill-switch write, SQL admin). Every app reaches SQL with its own contained user "
           "through the private endpoint; verifiers can read but not use the signing key. No workload holds a Graph application permission "
           "or a role on the job; the job holds no Key Vault role.", 20, 520, 590, 110)
    d.save("05-identity-roles-trust.drawio")


if __name__ == "__main__":
    fig01()
    fig03()
    fig04()
    fig05()
