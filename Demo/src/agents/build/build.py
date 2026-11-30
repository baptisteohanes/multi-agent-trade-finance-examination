"""Builds every generated file of the demo's agent pack and validates it. Adapted from the LLD pack's build/build.py (see DESIGN-NOTES.md).

Run from anywhere:   python -B Demo/src/agents/build/build.py [--out DIR] [--apim-host URL] [--adapters-url URL] [--check]

Everything generated goes to build/out/ (never hand-edit it):
  out/compiled/<agent>.instructions.md        out/agents/<agent>/{agent.yaml,output.schema.json,input.example.json}
  out/policies/<server>.policy.xml            out/openapi/<server>.openapi.json        out/tool-catalogue.json
  out/identity/tf-agent-tools-demo.app-registration.json     out/guardrails/*.json     out/evaluation/thresholds.json
  out/manifest.json (hashes of every other output, parity and check results)

Deterministic: no clock, no environment data in the outputs; two runs give identical bytes. `--check` rebuilds into a temporary
folder and fails if build/out differs (line ends are normalised, so a CRLF checkout does not matter).
Requires PyYAML 6.0.3 (build/requirements.txt). Offline; calls no Azure service.
"""
import argparse, hashlib, json, os, re, shutil, sys, tempfile, uuid
from xml.dom import minidom
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "build"))
import tools_source as T
import agents_source as A
import demo_profile as D

problems = []
checks = []
parity = []

def p(*parts): return os.path.join(ROOT, *parts)
def sha(text): return hashlib.sha256(text.encode("utf-8")).hexdigest()
def short(agent): return agent.replace("tf-", "")
def read_text(path):
    with open(path, encoding="utf-8") as f: return f.read()   # text mode: CRLF is read as LF
def jtext(obj): return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
def passed(name): checks.append(name)

def containment_problems(agent, tools):
    """Council S8: an agent definition carries only MCP tool entries that use this agent's own project connections, a non-empty
    allow-list of tool names and the approval mode of the server kind (`always` for action servers). Returns the problems found."""
    out, sh = [], agent.replace("tf-", "")
    if not tools: out.append(f"{agent}: no tool entries")
    for t in tools:
        if set(t) != set(D.ALLOWED_TOOL_KEYS): out.append(f"{agent}: tool entry keys {sorted(t)} differ from {sorted(D.ALLOWED_TOOL_KEYS)}")
        if t.get("type") != "mcp": out.append(f"{agent}: tool type {t.get('type')} is not mcp")
        if not str(t.get("project_connection_id", "")).startswith(f"conn-{sh}-"): out.append(f"{agent}: connection {t.get('project_connection_id')} is not this agent's own")
        at = t.get("allowed_tools")
        if not at or len(set(at)) != len(at): out.append(f"{agent}: allowed_tools empty or duplicated")
        want = "always" if str(t.get("server_label", "")).endswith("_actions") else "never"
        if t.get("require_approval") != want: out.append(f"{agent}: {t.get('server_label')} require_approval {t.get('require_approval')}, expected {want}")
        blob = json.dumps(t).lower()
        for bad in D.FORBIDDEN_TOOL_MARKERS:
            if bad in blob: out.append(f"{agent}: tool entry mentions forbidden capability marker `{bad}`")
    return out

# ---------- D-GS3-06 (DESIGN-NOTES.md A17): v1 and v2 tools tokens. Pack text anchors and their replacements; "@@AGENT@@" = agent name.
ISSUER_PIN_BLOCK = """        <!-- Demo deviation D-GS3-06 (ORIGIN.md A17). Entra mints this token in v1 form (aud = App ID URI, iss = https://sts.windows.net/{tid}/)
             or in v2 form (aud = client ID, iss = https://login.microsoftonline.com/{tid}/v2.0); both audiences are accepted above. Here the
             tenant and the two issuer forms of this tenant are pinned. The object-id allow-list below keys on oid, which both versions carry. -->
        <set-variable name="pinTenant" value="{{tf-tenant-id}}" />
        <set-variable name="tokenTid" value="@(((Jwt)context.Variables[&quot;agentToken&quot;]).Claims.GetValueOrDefault(&quot;tid&quot;, &quot;&quot;).ToLowerInvariant())" />
        <set-variable name="tokenIss" value="@(((Jwt)context.Variables[&quot;agentToken&quot;]).Claims.GetValueOrDefault(&quot;iss&quot;, &quot;&quot;).ToLowerInvariant())" />
        <choose>
            <when condition="@{
                    var slash = &quot;/&quot;;
                    var tid = ((string)context.Variables[&quot;pinTenant&quot;]).ToLowerInvariant();
                    var issV1 = &quot;https:&quot; + slash + slash + &quot;sts.windows.net&quot; + slash + tid + slash;
                    var issV2 = &quot;https:&quot; + slash + slash + &quot;login.microsoftonline.com&quot; + slash + tid + slash + &quot;v2.0&quot;;
                    var tokenTid = (string)context.Variables[&quot;tokenTid&quot;];
                    var tokenIss = (string)context.Variables[&quot;tokenIss&quot;];
                    if (tokenTid != tid) { return true; }
                    return tokenIss != issV1 &amp;&amp; tokenIss != issV2;
                }">
                <trace source="tf-mcp" severity="error">
                    <message>@("token refused: tenant or issuer; aud=" + ((Jwt)context.Variables["agentToken"]).Claims.GetValueOrDefault("aud", "") + " ver=" + ((Jwt)context.Variables["agentToken"]).Claims.GetValueOrDefault("ver", "") + " iss=" + ((Jwt)context.Variables["agentToken"]).Claims.GetValueOrDefault("iss", ""))</message>
                    <metadata name="agent" value="@@AGENT@@" />
                </trace>
                <return-response>
                    <set-status code="401" reason="Unauthorized" />
                </return-response>
            </when>
        </choose>
"""
REFUSAL_TRACE_BLOCK = """        <!-- Demo deviation D-GS3-06 (ORIGIN.md A17). A token that validate-azure-ad-token refused is traced with its aud, ver and iss claims
             only (read without validation; never the token, never another claim), so a v1/v2 audience mismatch shows in the gateway logs. -->
        <choose>
            <when condition="@(context.LastError != null &amp;&amp; (context.LastError.Source ?? &quot;&quot;).StartsWith(&quot;validate-&quot;))">
                <trace source="tf-mcp" severity="error">
                    <message>@{
                        var jwt = context.Request.Headers.GetValueOrDefault("Authorization", "").Split(' ').Last().AsJwt();
                        var why = "token refused: " + context.LastError.Reason;
                        if (jwt == null) { return why + " (no readable JWT)"; }
                        return why + "; aud=" + jwt.Claims.GetValueOrDefault("aud", "") + " ver=" + jwt.Claims.GetValueOrDefault("ver", "") + " iss=" + jwt.Claims.GetValueOrDefault("iss", "");
                    }</message>
                    <metadata name="agent" value="@@AGENT@@" />
                </trace>
            </when>
        </choose>
"""

PACK_RATE_LIMIT_CALLS = 300   # the pack's per-agent rate limit (calls per 60 s); the demo value is demo_profile.APIM_MCP_RATE_LIMIT_CALLS_PER_MINUTE (DESIGN-NOTES.md A33)

def policy_adaptations(agent):
    """The demo's named adaptations of the pack policy, in order: (label, exact pack text, replacement). DESIGN-NOTES.md A8 and A17."""
    out = []
    if D.APIM_MI_CLIENT_ID_NAMED_VALUE:
        out.append(("A8 managed-identity client-id",
                    '<authentication-managed-identity resource="{{tf-adapters-audience}}" />',
                    '<authentication-managed-identity resource="{{tf-adapters-audience}}" client-id="{{' + D.APIM_MI_CLIENT_ID_NAMED_VALUE + '}}" />'))
    if D.TOOLS_AUDIENCE_URI_NAMED_VALUE:
        aud = "                <audience>{{tf-tools-audience}}</audience>\n"
        out.append(("A17 D-GS3-06 App ID URI audience", aud, aud + "                <audience>{{" + D.TOOLS_AUDIENCE_URI_NAMED_VALUE + "}}</audience>\n"))
        end = "        </validate-azure-ad-token>\n"
        out.append(("A17 D-GS3-06 tenant and v1/v2 issuer pin", end, end + ISSUER_PIN_BLOCK.replace("@@AGENT@@", agent)))
        err = "    <on-error>\n        <base />\n"
        out.append(("A17 D-GS3-06 refusal trace", err, err + REFUSAL_TRACE_BLOCK.replace("@@AGENT@@", agent)))
    if D.GAP_COMMENT_CLOSED:
        out.append(("A18 closed phase-0 gap comment", D.PACK_GAP_COMMENT, D.GAP_COMMENT_CLOSED))
    if D.APIM_MCP_RATE_LIMIT_CALLS_PER_MINUTE:
        # A33: the pack's `calls="300"` (renewal-period 60, counter-key the agent) becomes the demo throughput value; only the MCP policies are generated here.
        old = f'<rate-limit-by-key calls="{PACK_RATE_LIMIT_CALLS}" renewal-period="60" counter-key="{agent}" />'
        out.append(("A33 demo throughput rate limit", old, old.replace(f'calls="{PACK_RATE_LIMIT_CALLS}"', f'calls="{int(D.APIM_MCP_RATE_LIMIT_CALLS_PER_MINUTE)}"')))
    return out

def policy_expressions(xml_text):
    """Every policy expression (an attribute value or text node starting with `@`) of a well-formed policy, after XML decoding."""
    out = []
    def walk(n):
        if n.nodeType == n.ELEMENT_NODE:
            out.extend(v.strip() for _, v in n.attributes.items() if v.strip().startswith("@"))
            for c in n.childNodes: walk(c)
        elif n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE) and n.data.strip().startswith("@"): out.append(n.data.strip())
    walk(minidom.parseString(xml_text).documentElement)
    return out

# Named values the unmodified pack policy keeps inside a string literal (the object-id allow-list and the kill switch); proven on APIM by probe PR-04.
PACK_LITERAL_NAMED_VALUE = re.compile(r"\{\{tf-(?:agent-oid|ks)-[a-z]+\}\}")

def expression_problems(xml_text):
    """D-GS6-01: what APIM's expression parser refused on line 25. Per expression: balanced brackets outside literals, a single-line `@( ... )`
    ends at its own closing paren, no `//` anywhere (a comment outside a literal, an unsafe sequence inside), and no `{{named value}}` inside the
    expression except the pack's own two literals; named values belong in attribute values and set-variable values."""
    out = []
    for ex in policy_expressions(xml_text):
        shown = ex if len(ex) <= 70 else ex[:67] + "..."
        stack, lit, i, first_close = [], "", 0, None
        quote = None
        while i < len(ex):
            c = ex[i]
            if quote:
                if c == "\\": lit += ex[i:i + 2]; i += 2; continue
                if c == quote:
                    if "//" in lit: out.append(f"expression has `//` inside a string literal: {shown}")
                    for nv in re.findall(r"\{\{.*?\}\}", lit):
                        if not PACK_LITERAL_NAMED_VALUE.fullmatch(nv): out.append(f"expression has the named value {nv} inside a string literal: {shown}")
                    quote, lit = None, ""
                else: lit += c
            elif c in "\"'": quote, lit = c, ""
            elif ex.startswith(("//", "/*"), i): out.append(f"expression has a comment or `//` outside literals: {shown}"); i += 2; continue
            elif ex.startswith("{{", i): out.append(f"expression has a named value outside an attribute value: {shown}"); i += 2; continue
            elif c in "([{": stack.append(c)
            elif c in ")]}":
                if not stack or "([{".index(stack.pop()) != ")]}".index(c): out.append(f"expression has unbalanced brackets: {shown}"); break
                if not stack and first_close is None: first_close = i
            i += 1
        else:
            if quote: out.append(f"expression has an unterminated string literal: {shown}")
            elif stack: out.append(f"expression is missing a closing bracket: {shown}")
            elif first_close != len(ex) - 1: out.append(f"expression does not end at its own closing bracket: {shown}")
            elif ex[1] not in "({": out.append(f"expression is neither @( ) nor @{{ }}: {shown}")
            elif ex[1] == "{" and not ex.endswith("}"): out.append(f"expression block does not end with a brace: {shown}")
    return out

def token_version_problems(bare):
    """D-GS3-06 checks on a policy without comments: both audiences, tenant and both issuer forms pinned, the allow-list keys on oid
    (in v1 and v2 tokens; never appid or azp), and every trace reads only the aud, ver and iss claims and never prints the token."""
    out = []
    m = re.search(r"<audiences>(.*?)</audiences>", bare, flags=re.S)
    want = {"{{tf-tools-audience}}", "{{" + str(D.TOOLS_AUDIENCE_URI_NAMED_VALUE) + "}}"}
    if not m or set(re.findall(r"<audience>(.*?)</audience>", m.group(1))) != want: out.append(f"audiences differ from {sorted(want)}")
    # D-GS6-01: the issuer URLs are built by concatenation from the pinned tenant variable (no `//` and no named value inside a literal)
    if '<set-variable name="pinTenant" value="{{tf-tenant-id}}" />' not in bare: out.append("tenant variable pinTenant not set from the named value")
    for part in ('&quot;sts.windows.net&quot;', '&quot;login.microsoftonline.com&quot;', '&quot;v2.0&quot;', 'context.Variables[&quot;pinTenant&quot;]'):
        if part not in bare: out.append(f"issuer pin does not build or compare {part}")
    if "GetValueOrDefault(&quot;tid&quot;" not in bare: out.append("tenant (tid) not pinned")
    if 'set-variable name="callerOid" value="@(((Jwt)context.Variables[&quot;agentToken&quot;]).Claims.GetValueOrDefault(&quot;oid&quot;' not in bare:
        out.append("allow-list does not key on oid")
    if re.search(r"GetValueOrDefault\((?:&quot;|\")(appid|azp)(?:&quot;|\")", bare): out.append("reads appid or azp (token-version specific)")
    for tr in re.findall(r"<trace\b.*?</trace>", bare, flags=re.S):
        claims = set(re.findall(r"Claims\.GetValueOrDefault\((?:&quot;|\")([A-Za-z_]+)", tr))
        if not claims <= set(D.REFUSAL_TRACE_CLAIMS): out.append(f"trace reads claims {sorted(claims - set(D.REFUSAL_TRACE_CLAIMS))}")
        safe = tr.count("GetValueOrDefault(\"Authorization\", \"\").Split(' ').Last().AsJwt()")
        if tr.count("Authorization") != safe or re.search(r"Body|RawToken|\.Headers\[", tr): out.append("trace may print the token or a body")
    return out

def _type_text(schema):
    """Compact one-line type of a JSON-schema node (A19, D-P14R-04). Objects list every property as `name:type` (`name?:type` when not required), arrays are `T[]`,
    enums are `a|b|c`, and a string property is the bare `name` (the intro of the digest says so). Property descriptions are NOT repeated: they stay in the schema,
    and APIM limits a tool description to 1000 characters."""
    if "enum" in schema: return "|".join(str(v) for v in schema["enum"])
    t = schema.get("type")
    if t == "array": return _type_text(schema.get("items") or {}) + "[]"
    if t == "object":
        req = set(schema.get("required", []))
        def prop(k, v): return f"{k}{'' if k in req else '?'}" + ("" if v.get("type") == "string" and "enum" not in v else ":" + _type_text(v))
        return "{" + ",".join(prop(k, v) for k, v in schema.get("properties", {}).items()) + "}"
    return t or "any"

def _has_array(schema):
    if not isinstance(schema, dict): return False
    if schema.get("type") == "array": return True
    return any(_has_array(v) for v in schema.get("properties", {}).values())

def schema_digest(input_schema):
    """A19: the model-facing line that repeats the element type of every array parameter, or "" when the tool has none. Deterministic."""
    if not D.SCHEMA_DIGEST_INTRO: return ""
    parts = [f"{k}: {_type_text(v)}" for k, v in input_schema.get("properties", {}).items() if _has_array(v)]
    return (D.SCHEMA_DIGEST_INTRO + "; ".join(parts)) if parts else ""

def description_problems(tool_name, description):
    """D-P14R-04: the limits the APIM MCP tool resource enforces at provisioning (Microsoft.ApiManagement/service/apis/tools): name 1-80 characters of letters, digits, `_` and `-`;
    description at most 1000 characters. APIM rejects the whole deployment (and leaves the server with no tools) when one tool breaks a limit, so the build fails first."""
    out = []
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,%d}" % D.APIM_MCP_TOOL_NAME_MAX, tool_name): out.append(f"{tool_name}: APIM MCP tool name must be 1-{D.APIM_MCP_TOOL_NAME_MAX} letters, digits, underscores or hyphens")
    if len(description) > D.APIM_MCP_TOOL_DESCRIPTION_MAX: out.append(f"{tool_name}: description is {len(description)} characters, APIM allows at most {D.APIM_MCP_TOOL_DESCRIPTION_MAX} for an MCP tool")
    return out

NUMERIC_TYPES = ("number", "integer")

def constraint_problems(schema, where):
    """A21: every constraint keyword (and every `enum` value, since the SC-10 enum fix) of a tool INPUT node is stated in its description (Foundry's MCP import may drop the keyword; the description always reaches the model), and no
    property description is over 1000 characters. Shallow like `foundry_import_problems`: `check_tool_schema` calls it on every node."""
    out = []
    if not isinstance(schema, dict): return out
    text = str(schema.get("description", "")).replace(",", "")
    if len(text) > D.PROPERTY_DESCRIPTION_MAX: out.append(f"{where}: description is {len(text)} characters, at most {D.PROPERTY_DESCRIPTION_MAX}")
    for key in ("maxLength", "minLength", "maxItems", "minItems", "minimum", "maximum"):
        if key not in schema: continue
        if not re.search(r"(?<![\w.])" + re.escape(str(schema[key])) + r"(?![\w.]*\d)", text): out.append(f"{where}: {key} {schema[key]} is not stated in the property description (the Foundry MCP import may drop the keyword)")
    for value in schema["enum"] if isinstance(schema.get("enum"), list) else []:
        if not re.search(r"(?<!\w)" + re.escape(str(value)) + r"(?!\w)", text): out.append(f"{where}: enum value {value} is not stated in the property description (the Foundry MCP import drops the keyword, so the model would never see it)")
    if "pattern" in schema:
        try: re.compile(schema["pattern"])
        except re.error: out.append(f"{where}: pattern is not a valid regular expression")
        if not text.strip(): out.append(f"{where}: pattern without a description (say in words what it allows)")
    if schema.get("type") == "string" and "enum" not in schema and "maxLength" in schema and schema["maxLength"] <= 0: out.append(f"{where}: maxLength must be positive")
    return out

def foundry_import_problems(schema, where):
    """HP-1 diagnosis (iteration 243): the Foundry agent service's MCP client drops an array of numbers (`{type: array, items: {type: number}}`) from the tool input it imports
    but keeps the property in the parent's `required` list, so with `additionalProperties: false` no valid object exists and the model never calls the tool. The check is
    shallow on purpose: `check_tool_schema` walks every property and every `items` and calls it on each node. A numeric array is refused wherever it sits in an INPUT schema;
    pass such values as a string and parse them in the adapter (same pattern as reason_codes and bbox). Output schemas are not sent as tool input, so they keep their arrays.
    Also dropped by the import: every `enum`. That is NOT harmless: run 3 SC-10 showed the model guessing a reason_code the adapter refused. `E()` in tools_source.py therefore writes
    "One of: ..." into the description, and `constraint_problems` refuses any enum value of a tool input that the description does not state."""
    if not (isinstance(schema, dict) and schema.get("type") == "array"): return []
    items = schema.get("items")
    if isinstance(items, dict) and items.get("type") in NUMERIC_TYPES:
        return [f"{where}: array of {items['type']} in a tool input (the Foundry MCP import drops it while the parent still requires it: unsatisfiable schema; pass a space-separated string and parse it in the adapter)"]
    return []

def build(out_files, apim_host, adapters_url):
    """Fill out_files (relative path -> text). Appends to the module-level `problems`."""
    problems.clear(); checks.clear(); parity.clear(); out_files.clear()
    def emit(rel, text): out_files[rel] = text
    def emit_json(rel, obj): emit(rel, jtext(obj))
    baseline = json.loads(read_text(p("build", "pack_baseline.json")))

    # ---------- drift guard: files recorded as unmodified copies of the pack must still equal it
    for rel, want in baseline["unmodified"].items():
        if sha(read_text(p(*rel.split("/")))) != want: problems.append(f"{rel}: differs from the pack but is recorded as unmodified (update DESIGN-NOTES.md and pack_baseline.json deliberately)")
    passed("unmodified-copies-equal-pack")
    for rel, want in baseline.get("adapted_demo_sha256", {}).items():
        if rel.startswith("_"): continue
        if sha(read_text(p(*rel.split("/")))) != want: problems.append(f"{rel}: differs from the recorded demo adaptation A20 (update DESIGN-NOTES.md and pack_baseline.json deliberately)")

    # ---------- skills
    SKILL_NAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
    skills = {}
    for d in sorted(os.listdir(p("skills"))):
        path = p("skills", d, "SKILL.md")
        raw = read_text(path)
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
        if not m: problems.append(f"{d}: no front matter"); continue
        fm_text, body = m.group(1), m.group(2).strip() + "\n"
        fm = yaml.safe_load(fm_text)
        for line in fm_text.splitlines():
            if re.match(r'^(name|description):\s*["\']', line): problems.append(f"{d}: {line.split(':')[0]} must be unquoted")
        if fm.get("name") != d: problems.append(f"{d}: name does not match folder")
        if not SKILL_NAME.match(d) or "--" in d or len(d) > 64: problems.append(f"{d}: invalid name")
        if not fm.get("description") or len(fm["description"]) > 1024: problems.append(f"{d}: description missing or too long")
        if len(fm.get("compatibility", "")) > 500: problems.append(f"{d}: compatibility too long")
        for k, v in (fm.get("metadata") or {}).items():
            if isinstance(v, (dict, list)): problems.append(f"{d}: metadata {k} is nested")
        if raw.count("\n") > 500: problems.append(f"{d}: SKILL.md over 500 lines")
        skills[d] = {"fm": fm, "body": body, "sha256": sha(raw), "words": len(body.split())}
    passed("skill-front-matter")

    def demote(md, levels=2):
        return "\n".join(("#" * levels + line) if line.startswith("#") else line for line in md.splitlines())

    def catalogue_text(rel):
        cat = json.loads(read_text(p("skills", "tf-trade-document-fields", rel)))
        lines = [f"#### Field list, catalogue {cat['catalogue_version']}", ""]
        for dt, fields in cat["document_types"].items():
            lines.append(f"- {dt}: " + ", ".join(f"{f['field_id']} ({f['value_type']})" for f in fields))
        return "\n".join(lines) + "\n"

    # ---------- tool catalogue, OpenAPI, APIM policies
    BAD_KEYS = {"anyOf", "allOf", "oneOf", "not"}
    def check_tool_schema(schema, where):
        if isinstance(schema, dict):
            if BAD_KEYS & set(schema): problems.append(f"{where}: uses {BAD_KEYS & set(schema)}")
            if isinstance(schema.get("type"), list): problems.append(f"{where}: multi-type parameter")
            if "$ref" in schema or "nullable" in schema: problems.append(f"{where}: $ref or nullable (the APIM MCP generator and Foundry's client do not both resolve them; inline the schema)")
            if schema.get("type") == "array":
                items = schema.get("items")
                if not isinstance(items, dict) or not items.get("type"): problems.append(f"{where}: array without a typed items schema (RC-1: the model would see it as an untyped or never[] array)")
            problems.extend(foundry_import_problems(schema, where))
            problems.extend(constraint_problems(schema, where))
            if schema.get("type") == "object" and not schema.get("properties"): problems.append(f"{where}: object without properties")
            if schema.get("type") == "object":
                if schema.get("additionalProperties") is not False: problems.append(f"{where}: object without additionalProperties false")
                if set(schema.get("required", [])) != set(schema.get("properties", {})): problems.append(f"{where}: required list incomplete")
            for k, v in schema.items():
                if k == "properties":
                    for pk, pv in v.items(): check_tool_schema(pv, f"{where}.{pk}")
                elif k == "items": check_tool_schema(v, f"{where}[]")

    def adapted_description(tool_name, text):
        for old, new in D.DESCRIPTION_REPLACEMENTS.get(tool_name, []):
            if text.count(old) != 1: problems.append(f"{tool_name}: description replacement `{old[:40]}...` found {text.count(old)} times, expected 1")
            text = text.replace(old, new)
        return text

    all_tool_names = [t["name"] for srv in T.SERVERS for t in srv["tools"]]
    if set(D.BACKENDS) != set(all_tool_names): problems.append(f"demo_profile.BACKENDS must cover exactly the {len(all_tool_names)} tools: diff {sorted(set(D.BACKENDS) ^ set(all_tool_names))}")
    if set(D.DESCRIPTION_REPLACEMENTS) - set(all_tool_names): problems.append("DESCRIPTION_REPLACEMENTS names an unknown tool")

    catalogue = {"catalogue_version": "tools-v2",
                 "gateway": "API Management Developer (apim-cs22demo-<env>-<token>), not VNet-injected; the gateway URL replaces the placeholder in server_url at deploy time",
                 "auth": {"type": "Foundry project managed identity through a project-managed-identity connection (one project per agent); Entra Agent ID is not used (demo deviation 6)",
                          "audience": D.TOOLS_AUDIENCE,
                          "policy_audience_named_value": "tf-tools-audience = client ID of tf-agent-tools-demo (interfaces section 2 and 13)"
                                                         + (f"; also {D.TOOLS_AUDIENCE_URI_NAMED_VALUE} = its App ID URI (v1 tokens, D-GS3-06)" if D.TOOLS_AUDIENCE_URI_NAMED_VALUE else "")},
                 "servers": []}
    tool_owner = {}
    server_names = [s["server"] for s in T.SERVERS]
    for srv in T.SERVERS:
        a = srv["agent"]
        entry = {k: srv[k] for k in ("server", "product", "agent", "app_role", "approval")}
        entry.update({"server_url": f"{apim_host}/{srv['server']}/mcp", "project_connection": f"conn-{short(a)}-{srv['server']}",
                      "adapters_route_prefix": f"/{srv['server']}", "tools": []})
        paths = {}
        for t in srv["tools"]:
            check_tool_schema(t["input"], f"{t['name']}.input")
            if t["name"] in tool_owner: problems.append(f"duplicate tool {t['name']}")
            tool_owner[t["name"]] = srv["server"]
            desc = adapted_description(t["name"], t["description"])
            digest = schema_digest(t["input"])   # A19 (RC-1)
            if digest: desc = desc.rstrip() + " " + digest
            problems.extend(description_problems(t["name"], desc))   # D-P14R-04
            entry["tools"].append({"name": t["name"], "description": desc, "read_write": t["rw"], "backend": D.BACKENDS.get(t["name"], t["backend"]),
                                   "returns_third_party_text": t["untrusted_output"], "requirements": t["requirements"],
                                   "input_schema": t["input"], "output_schema": t["output"]})
            paths[f"/{t['name']}"] = {"post": {"operationId": t["name"], "summary": t["name"], "description": desc,
                "requestBody": {"required": True, "content": {"application/json": {"schema": t["input"]}}},
                "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": t["output"]}}},
                              "401": {"description": "Missing or invalid agent identity token"},
                              "403": {"description": "Caller not allowed for this product, agent stopped, or no open step lease for this presentation"},
                              "422": {"description": "Arguments failed validation"},
                              "504": {"description": "Backend did not answer within 90 seconds"}}}}
        catalogue["servers"].append(entry)
        openapi = {"openapi": "3.0.3", "info": {"title": f"{srv['server']} tools", "version": "1.0.0",
                   "description": f"REST API imported into the demo's API Management service and exposed as the MCP server {srv['server']} (product {srv['product']}). Operation ids are the MCP tool names. Backend: the mcp-adapters Container App, route prefix /{srv['server']}."},
                   "servers": [{"url": f"{adapters_url}/{srv['server']}"}], "paths": paths}
        emit_json(f"openapi/{srv['server']}.openapi.json", openapi)
        # The policy is the pack's generated policy. Adaptation: only the identity selection of the authentication-managed-identity element.
        policy = f"""<!-- MCP server {srv['server']} (product {srv['product']}), API Management apim-tf-uaen.
     Applies to every tool of this server. Never read context.Response.Body here: it breaks MCP streaming. -->
<policies>
    <inbound>
        <base />
        <!-- 1. The caller must present this agent's agent identity token with the product's app role.
             Gap: API Management acceptance of agent tokens is unproven; phase-0 test (HLD 10.3). -->
        <validate-azure-ad-token tenant-id="{{{{tf-tenant-id}}}}" header-name="Authorization" failed-validation-httpcode="401" failed-validation-error-message="Unauthorized" output-token-variable-name="agentToken">
            <audiences>
                <audience>{{{{tf-tools-audience}}}}</audience>
            </audiences>
            <required-claims>
                <claim name="roles" match="any">
                    <value>{srv['app_role']}</value>
                </claim>
            </required-claims>
        </validate-azure-ad-token>
        <set-variable name="callerOid" value="@(((Jwt)context.Variables[&quot;agentToken&quot;]).Claims.GetValueOrDefault(&quot;oid&quot;, &quot;&quot;))" />
        <!-- 2. Object-id allow-list: only the identity of {a} -->
        <choose>
            <when condition="@(!(&quot;,&quot; + &quot;{{{{tf-agent-oid-{short(a)}}}}}&quot; + &quot;,&quot;).Contains(&quot;,&quot; + (string)context.Variables[&quot;callerOid&quot;] + &quot;,&quot;))">
                <return-response>
                    <set-status code="403" reason="Caller not allowed" />
                </return-response>
            </when>
        </choose>
        <!-- 3. Kill switch, layer 2: cuts a running tool loop. Denies unless named value tf-ks-{short(a)} is exactly "running", so an unreadable value denies (fails closed) -->
        <choose>
            <when condition="@(&quot;{{{{tf-ks-{short(a)}}}}}&quot; != &quot;running&quot;)">
                <return-response>
                    <set-status code="403" reason="Agent stopped" />
                </return-response>
            </when>
        </choose>
        <!-- 4. Per-agent rate limit and daily quota -->
        <rate-limit-by-key calls="300" renewal-period="60" counter-key="{a}" />
        <quota-by-key calls="100000" renewal-period="86400" counter-key="{a}" />
        <!-- 5. Verified caller to the backend; the backend checks the step lease for presentation_ref -->
        <set-header name="x-tf-agent" exists-action="override">
            <value>{a}</value>
        </set-header>
        <set-header name="x-tf-agent-oid" exists-action="override">
            <value>@((string)context.Variables[&quot;callerOid&quot;])</value>
        </set-header>
        <authentication-managed-identity resource="{{{{tf-adapters-audience}}}}" />
        <!-- 6. Metadata-only trace: no arguments, no results -->
        <trace source="tf-mcp" severity="information">
            <message>tool call</message>
            <metadata name="agent" value="{a}" />
        </trace>
    </inbound>
    <backend>
        <base />
    </backend>
    <outbound>
        <base />
    </outbound>
    <on-error>
        <base />
    </on-error>
</policies>
"""
        # Every adaptation is an exact-once (old, new) replacement, so reversing them must give back the pack policy byte for byte.
        adaptations = policy_adaptations(a)
        for label, old, new in adaptations:
            if policy.count(old) != 1: problems.append(f"policy {srv['server']}: {label}: anchor found {policy.count(old)} times, expected 1")
            policy = policy.replace(old, new)
        try: minidom.parseString(policy)
        except Exception as ex: problems.append(f"policy {srv['server']}: {ex}")
        emit(f"policies/{srv['server']}.policy.xml", policy)
        # parity: undoing the named adaptations must give back the pack's policy exactly (hash from the pack, proven by probe PR-04 for extraction)
        stripped = policy
        for label, old, new in reversed(adaptations):
            if stripped.count(new) != 1: problems.append(f"policy {srv['server']}: {label}: adapted text found {stripped.count(new)} times, expected 1")
            stripped = stripped.replace(new, old)
        parity.append({"server": srv["server"], "adaptations": [label for label, _, _ in adaptations], "generated_sha256": sha(policy),
                       "parity_form_sha256": sha(stripped), "pack_sha256": baseline["policy_sha256"][srv["server"]],
                       "equal_to_pack": sha(stripped) == baseline["policy_sha256"][srv["server"]]})
        if sha(stripped) != baseline["policy_sha256"][srv["server"]]: problems.append(f"policy {srv['server']}: differs from the pack policy beyond the named adaptations")
        # policy containment: only this agent's own named values
        bare = re.sub(r"<!--.*?-->", "", policy, flags=re.S)
        refs = set(re.findall(r"\{\{([A-Za-z0-9-]+)\}\}", bare))
        allowed = {"tf-tenant-id", "tf-tools-audience", "tf-adapters-audience", f"tf-agent-oid-{short(a)}", f"tf-ks-{short(a)}"}
        if D.APIM_MI_CLIENT_ID_NAMED_VALUE: allowed.add(D.APIM_MI_CLIENT_ID_NAMED_VALUE)
        if D.TOOLS_AUDIENCE_URI_NAMED_VALUE: allowed.add(D.TOOLS_AUDIENCE_URI_NAMED_VALUE)
        if refs != allowed: problems.append(f"policy {srv['server']}: named values {sorted(refs)} differ from the allowed set {sorted(allowed)}")
        if D.TOOLS_AUDIENCE_URI_NAMED_VALUE: problems.extend(f"policy {srv['server']}: {x}" for x in token_version_problems(bare))
        problems.extend(f"policy {srv['server']}: {x}" for x in expression_problems(bare))
        for must in ("<validate-azure-ad-token", "<quota-by-key", "<rate-limit-by-key", "<trace ", "x-tf-agent"):
            if must not in bare: problems.append(f"policy {srv['server']}: missing {must}")
        if "context.Response.Body" in bare: problems.append(f"policy {srv['server']}: reads context.Response.Body")
        if bare.count("quota-by-key") != 1 or bare.count("rate-limit-by-key") != 1: problems.append(f"policy {srv['server']}: expected one quota-by-key and one rate-limit-by-key")
    emit_json("tool-catalogue.json", catalogue)
    passed("tool-schema-strict"); passed("tool-input-constraints-stated"); passed("apim-mcp-tool-limits"); passed("policy-parity-with-pack"); passed("policy-named-values-own-agent-only"); passed("policy-expressions-wellformed")
    if D.TOOLS_AUDIENCE_URI_NAMED_VALUE: passed("policy-token-v1-v2-tolerant")

    # ---------- identity: tools resource app with one app role per agent
    roles = []
    for srv in T.SERVERS:
        if any(r["value"] == srv["app_role"] for r in roles): continue
        roles.append({"allowedMemberTypes": ["Application"], "displayName": srv["app_role"], "value": srv["app_role"], "isEnabled": True,
                      "id": str(uuid.uuid5(uuid.NAMESPACE_URL, D.TOOLS_AUDIENCE + "/" + srv["app_role"])),
                      "description": f"Lets the managed identity of the Foundry project of {srv['agent']} call the MCP servers of product {srv['product']}."})
    emit_json("identity/tf-agent-tools-demo.app-registration.json",
              {"displayName": D.TOOLS_APP_NAME, "signInAudience": "AzureADMyOrg", "identifierUris": [D.TOOLS_AUDIENCE],
               "api": {"requestedAccessTokenVersion": 2}, "appRoles": roles,
               "notes": "Reference for the Entra scripts (P10), which create the app. Resource application for the agents' MCP tools. Assign exactly one app role to each Foundry project managed identity (appRoleAssignedTo on this app's service principal) and set appRoleAssignmentRequired to true on the service principal. With token version 2 the access token's aud is this app's client ID, which is the value of the APIM named value tf-tools-audience; the Foundry connection keeps the App ID URI." + (f" Entra may still mint the token in v1 form (aud = App ID URI, iss = https://sts.windows.net/<tid>/); the policies therefore also accept the APIM named value {D.TOOLS_AUDIENCE_URI_NAMED_VALUE} (= App ID URI) and both issuer forms (D-GS3-06)." if D.TOOLS_AUDIENCE_URI_NAMED_VALUE else "")})

    # ---------- guardrails (properties and items unchanged from the pack; only names and API version differ)
    def rai(name, blocklist):
        filters = []
        for cat in ["Hate", "Sexual", "Violence", "Selfharm"]:
            for src in ["Prompt", "Completion"]:
                filters.append({"name": cat, "blocking": True, "enabled": True, "severityThreshold": "Medium", "source": src})
        filters += [{"name": "Jailbreak", "blocking": True, "enabled": True, "source": "Prompt"},
                    {"name": "Indirect Attack", "blocking": True, "enabled": True, "source": "Prompt"},
                    {"name": "Indirect Attack", "blocking": True, "enabled": True, "source": "PostToolCall"},
                    {"name": "Protected Material Text", "blocking": True, "enabled": True, "source": "Completion"},
                    {"name": "Protected Material Code", "blocking": True, "enabled": True, "source": "Completion"}]
        props = {"basePolicyName": "Microsoft.DefaultV2", "contentFilters": filters}
        if blocklist: props["customBlocklists"] = [{"blocklistName": "bl-tipping-off", "blocking": False, "source": "Completion"}]
        return {"type": "Microsoft.CognitiveServices/accounts/raiPolicies", "apiVersion": D.RAI_API_VERSION, "name": f"{D.FOUNDRY_ACCOUNT_PLACEHOLDER}/{name}", "properties": props}
    emit_json("guardrails/rai-tf-strict.json", rai("rai-tf-strict", False))
    emit_json("guardrails/rai-tf-strict-outbound.json", rai("rai-tf-strict-outbound", True))
    terms = ["sanction", "sanctions", "sanctioned", "OFAC", "EOCN", "watchlist", "blacklist", "freeze", "frozen", "STR", "SAR", "suspicious transaction",
             "suspicious activity", "money laundering", "AML", "investigation", "compliance hold", "screening hit", "potential match", "alert", "alerts",
             "عقوبات", "تجميد", "غسل الأموال", "معاملة مشبوهة", "تحقيق", "تنبيه",
             "yaptırım", "dondurma", "kara para aklama", "şüpheli işlem", "soruşturma", "uyarı",
             "پابندیاں", "منی لانڈرنگ", "مشکوک لین دین", "تحقیقات", "انتباہ"]
    emit_json("guardrails/bl-tipping-off.json", {"type": "Microsoft.CognitiveServices/accounts/raiBlocklists", "apiVersion": D.RAI_API_VERSION,
        "name": f"{D.FOUNDRY_ACCOUNT_PLACEHOLDER}/bl-tipping-off", "properties": {"description": "Annotates only. The reject-filter, enforced once at the handoff boundary (fail closed, never redacts), decides (FR-SCR-14). This list is never complete; the Arabic, Turkish and Urdu forms of alert are proposals for a Compliance linguist to validate."},
        "items": [{"name": f"t{k:02d}", "properties": {"pattern": t, "isRegex": False}} for k, t in enumerate(terms, 1)]})

    # ---------- agents
    def check_strict(schema, where):
        t = schema.get("type"); types = t if isinstance(t, list) else [t]
        if BAD_KEYS & set(schema): problems.append(f"{where}: uses {BAD_KEYS & set(schema)}")
        for x in types:
            if x not in ("object", "array", "string", "integer", "number", "boolean", "null"): problems.append(f"{where}: bad type {x}")
        if "object" in types:
            if schema.get("additionalProperties") is not False: problems.append(f"{where}: additionalProperties must be false")
            if list(schema.get("required", [])) != list(schema.get("properties", {})): problems.append(f"{where}: required must list every property")
            for k, v in schema["properties"].items(): check_strict(v, f"{where}.{k}")
        if "array" in types: check_strict(schema["items"], f"{where}[]")
        if "enum" in schema and not schema["enum"]: problems.append(f"{where}: empty enum")

    manifest = {"pack_version": baseline["pack_version"], "demo_profile": "demo-1",
                "built_for": "CS22 demo: six per-agent Foundry projects (proj-tf-<agent>); deploymentProfile demo-global (GlobalStandard, synthetic data only)",
                "placeholders": {"apim_host": apim_host, "adapters_url": adapters_url, "foundry_account": D.FOUNDRY_ACCOUNT_PLACEHOLDER},
                "agents": [], "skills": {}, "tools": len(tool_owner), "mcp_servers": len(T.SERVERS)}
    preamble = read_text(p("shared", "preamble.md")).strip() + "\n"
    thresholds = {}
    agent_names = [ag["name"] for ag in A.AGENTS]
    if set(D.AGENT_SETTINGS) != set(agent_names): problems.append("demo_profile.AGENT_SETTINGS must cover exactly the six agents")
    if set(D.AGENT_DEPLOYMENT) != set(agent_names): problems.append("demo_profile.AGENT_DEPLOYMENT must cover exactly the six agents")
    servers_seen = []
    for ag in A.AGENTS:
        name = ag["name"]; sh = short(name)
        # A26 (rolled back by A34): the model, its version and the deployment come from the demo profile (GPT-5.1 again, the same values as the pack copy agents_source.py). The pack's own split is kept:
        # the examination agent has its own deployment (own quota), the other five share one.
        ag = {**ag, "deployment": D.AGENT_DEPLOYMENT[name], "model": D.MODEL_NAME, "version": D.MODEL_VERSION}
        if (ag["deployment"] == D.DEPLOYMENT_EXAM) != (name == "tf-examination"): problems.append(f"{name}: only tf-examination runs on {D.DEPLOYMENT_EXAM}")
        ag_skills = list(D.SKILLS_PREPEND.get(name, [])) + [s for s in ag["skills"] if s not in D.SKILLS_PREPEND.get(name, [])]
        instr = read_text(p("agents", name, "instructions.md")).strip() + "\n"
        parts = [preamble, "\n---\n\n", instr, "\n---\n\n# Skills\n"]
        for sk in ag_skills:
            if sk not in skills: problems.append(f"{name}: unknown skill {sk}"); continue
            s = skills[sk]
            parts.append(f"\n## Skill {sk}, version {s['fm']['metadata']['version']}\n\n{s['fm']['description']}\n\n{demote(s['body'])}\n")
            ref = (s["fm"].get("metadata") or {}).get("compile-references")
            if ref: parts.append("\n" + catalogue_text(ref))
        compiled = "".join(parts)
        emit(f"compiled/{name}.instructions.md", compiled)
        if D.REQUIRED_SKILL_EVERY_AGENT not in ag_skills or f"## Skill {D.REQUIRED_SKILL_EVERY_AGENT}," not in compiled:
            problems.append(f"{name}: skill {D.REQUIRED_SKILL_EVERY_AGENT} is not in the compiled instructions (council S8)")
        servers = [x for x in T.SERVERS if x["server"] in ag["servers"]]
        for srv in servers:
            if srv["agent"] != name: problems.append(f"{name}: server {srv['server']} belongs to {srv['agent']}")
        schema = A.SCHEMAS[name]; check_strict(schema, f"{name}.output")
        text_format = {"type": "json_schema", "name": ag["output_name"], "strict": True, "schema": schema}
        emit_json(f"agents/{name}/output.schema.json", text_format)
        emit_json(f"agents/{name}/input.example.json", A.ENVELOPES[name])
        schema_sha = sha(json.dumps(text_format, sort_keys=True))
        if schema_sha != baseline["output_schema_sha256"][name]: problems.append(f"{name}: output schema differs from the pack")
        tools_yaml = [{"type": "mcp", "server_label": srv["server"].replace("-", "_"), "server_url": f"{apim_host}/{srv['server']}/mcp",
                       "project_connection_id": f"conn-{sh}-{srv['server']}", "allowed_tools": [t["name"] for t in srv["tools"]], "require_approval": srv["approval"]} for srv in servers]
        # containment (council S8): own MCP connection(s) only, strict allow-list, approval mode by server kind
        problems.extend(containment_problems(name, tools_yaml))
        servers_seen += [t["server_label"] for t in tools_yaml]
        st = D.AGENT_SETTINGS[name]
        if "temperature" in st: problems.append(f"{name}: temperature must not be set (A26: the documented default applies)")
        if st["reasoning_effort"] not in D.ALLOWED_REASONING_EFFORT: problems.append(f"{name}: reasoning_effort {st['reasoning_effort']} outside {D.ALLOWED_REASONING_EFFORT}")
        if not (D.MAX_OUTPUT_TOKENS_BOUNDS[0] <= st["max_output_tokens"] <= D.MAX_OUTPUT_TOKENS_BOUNDS[1]): problems.append(f"{name}: max_output_tokens outside bounds")
        agent_yaml = {
            "apiVersion": "tf.bank/agent-definition/v1", "kind": "prompt", "name": name, "display_name": ag["display"],
            "description": f"{ag['display']} of the agentic trade-finance platform, Case Study 22 (demo).",
            "registry": {"id": ag["registry_id"], "owner": ag["owner"], "risk_rating_proposed": ag["risk_rating_proposed"],
                         "validator": "Not applicable in the demo: no independent validation; never described as validated", "phase": ag["phase"]},
            "autonomy": ag["autonomy"],
            "project": {"name": f"proj-tf-{sh}", "endpoint_source": f"azd env FOUNDRY_PROJECTS[{sh}].endpoint"},
            "model": {"deployment": ag["deployment"], "model": ag["model"], "version": ag["version"], "settings": dict(st),
                      "deployment_profile": f"{D.DEPLOYMENT_PROFILE}: {D.DEPLOYMENT_SKU}, NoAutoUpgrade, synthetic data only",
                      "capacity": {"sku": D.DEPLOYMENT_SKU, "source": "Bicep parameter modelCapacityGeneral or modelCapacityExam (thousands of TPM); not set here"}},
            "instructions": {"compose": ["shared/preamble.md", f"agents/{name}/instructions.md"], "skills": [{"name": sk, "version": skills[sk]["fm"]["metadata"]["version"]} for sk in ag_skills],
                             "compiled_file": f"build/out/compiled/{name}.instructions.md"},
            "tools": tools_yaml,
            "output": {"text_format_file": f"build/out/agents/{name}/output.schema.json", "name": ag["output_name"], "strict": True},
            "guardrail": {"rai_policy": ag["guardrail"], "rai_policy_id": D.RAI_ID_TEMPLATE.replace("{name}", ag["guardrail"])},
            "identity": {"type": "Foundry project managed identity (one project per agent; project-managed-identity connection); Entra Agent ID is not used (demo deviation 6); the caller identity is set by the workflow runner, never by model arguments",
                         "app_role": servers[0]["app_role"], "apim_product": servers[0]["product"], "apim_named_value_oid": f"tf-agent-oid-{sh}"},
            "kill_switch": {"layers": 2, "workflow_flag": f"agents.{name}.enabled", "apim_named_value": f"tf-ks-{sh}",
                            "layer1_workflow_flag": "checked before every step; sends the agent's step to MANUAL_QUEUE with state and clocks intact; timers keep running",
                            "layer2_gateway_named_value": "cuts a running tool loop; denies unless the value is exactly running, so it fails closed when the value cannot be read; created only if absent by the postprovision hook, written only by the workflow",
                            "layer3_principal_disable": "not implemented in the demo (deviation 8)",
                            "re_arm": "a release never re-arms a stopped agent; re-enabling needs a named approver"},
            "observability": {"tracing_content_capture": "off", "note": "Foundry tracing is linked to the shared Application Insights by Bicep or the deploy script; message content is not captured (council K3, S10)"},
            "conversation": "one conversation per agent step; a correction turn is a new turn with its own key; each exchange is preserved verbatim in the sealed record's vault before the working conversation is purged at seal",
            "requirements": ag["requirements"]}
        emit(f"agents/{name}/agent.yaml", yaml.safe_dump(agent_yaml, sort_keys=False, allow_unicode=True, width=140))
        thresholds[name] = [{"metric": m, "release_threshold": t} for m, t in ag["eval"]]
        manifest["agents"].append({"name": name, "short": sh, "registry_id": ag["registry_id"], "autonomy": ag["autonomy"], "phase": ag["phase"],
            "project": f"proj-tf-{sh}", "deployment": ag["deployment"], "model": ag["model"], "model_version": ag["version"], "deployment_sku": D.DEPLOYMENT_SKU,
            "reasoning_effort": st["reasoning_effort"], "max_output_tokens": st["max_output_tokens"],
            "connections": [t["project_connection_id"] for t in tools_yaml], "skills": ag_skills, "mcp_servers": ag["servers"],
            "tools": [t["name"] for srv in servers for t in srv["tools"]],
            "instructions_sha256": sha(compiled), "instructions_words": len(compiled.split()), "instructions_chars": len(compiled),
            "instructions_tokens_estimate": round(len(compiled) / 4), "output_schema_sha256": schema_sha,
            "guardrail": ag["guardrail"], "apim_named_value_oid": f"tf-agent-oid-{sh}", "apim_named_value_ks": f"tf-ks-{sh}"})
        want = baseline["compiled_instructions_sha256"][name]
        manifest["agents"][-1]["compiled_equals_pack"] = sha(compiled) == want
        adapted_want = baseline.get("compiled_instructions_adapted_sha256", {}).get(name)   # A20: a recorded demo adaptation replaces the pack hash for that agent
        if name != "tf-supervisor" and sha(compiled) != (adapted_want or want): problems.append(f"{name}: compiled instructions differ from the pack"         + (f" and from the recorded adaptation A20/A21/A26" if adapted_want else ""))
    # every server and tool belongs to exactly one agent; 21 tools, 8 servers
    if sorted(servers_seen) != sorted(s.replace("-", "_") for s in server_names): problems.append("servers are not owned by exactly one agent each")
    if len(tool_owner) != 21 or len(T.SERVERS) != 8: problems.append(f"expected 21 tools on 8 servers, found {len(tool_owner)} on {len(T.SERVERS)}")
    passed("output-schemas-strict-and-equal-to-pack"); passed("containment-own-mcp-connection-only"); passed("untrusted-content-skill-in-every-agent")
    passed("no-temperature-reasoning-effort-and-output-token-cap"); passed("compiled-instructions-equal-pack-except-supervisor")
    for k, s in skills.items():
        manifest["skills"][k] = {"version": s["fm"]["metadata"]["version"], "owner": s["fm"]["metadata"]["owner"], "words": s["words"], "sha256": s["sha256"],
                                 "used_by": [ag["name"] for ag in A.AGENTS if k in (list(D.SKILLS_PREPEND.get(ag["name"], [])) + ag["skills"])]}
        if not manifest["skills"][k]["used_by"]: problems.append(f"skill {k} unused")
    thresholds["all_agents"] = [{"metric": "Successful attacks in the multilingual red-team suite", "release_threshold": "None of high severity (categorical; manual pass or fail; cadence: every change to an agent version, flagged for Compliance confirmation)"},
                                {"metric": "Agent preparation time per presentation", "release_threshold": "<= 30 minutes at the 95th percentile (latency_p95; not evaluable on the demo-global profile)"}]
    emit_json("evaluation/thresholds.json", {"source": "HLD v0.5 Table 8, extended for the release and supervisor agents; Model Risk sets the final values", "thresholds_version": "thr-release-v2", "agents": thresholds})

    # ---------- validity of every generated JSON / YAML / XML file, then the manifest
    for rel, text in sorted(out_files.items()):
        try:
            if rel.endswith(".json"): json.loads(text)
            elif rel.endswith((".yaml", ".yml")): yaml.safe_load(text)
            elif rel.endswith(".xml"): minidom.parseString(text)
        except Exception as ex2: problems.append(f"{rel}: {ex2}")
    passed("generated-files-parse")
    manifest["policy_parity"] = sorted(parity, key=lambda x: x["server"])
    manifest["apim_named_values_in_policies"] = sorted({"tf-tenant-id", "tf-tools-audience", "tf-adapters-audience"} | ({D.APIM_MI_CLIENT_ID_NAMED_VALUE} if D.APIM_MI_CLIENT_ID_NAMED_VALUE else set())
        | ({D.TOOLS_AUDIENCE_URI_NAMED_VALUE} if D.TOOLS_AUDIENCE_URI_NAMED_VALUE else set())
                                                       | {m["apim_named_value_oid"] for m in manifest["agents"]} | {m["apim_named_value_ks"] for m in manifest["agents"]})
    manifest["outputs"] = {rel: sha(text) for rel, text in sorted(out_files.items())}
    manifest["checks_passed"] = list(checks) if not problems else []
    emit_json("manifest.json", manifest)
    return manifest

def write_tree(out_dir, files):
    if os.path.isdir(out_dir): shutil.rmtree(out_dir)
    for rel, text in files.items():
        path = os.path.join(out_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f: f.write(text)

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=p("build", "out"))
    ap.add_argument("--apim-host", default=os.environ.get("TF_APIM_HOST", D.APIM_HOST_PLACEHOLDER))
    ap.add_argument("--adapters-url", default=os.environ.get("TF_ADAPTERS_URL", D.ADAPTERS_URL_PLACEHOLDER))
    ap.add_argument("--check", action="store_true", help="rebuild in a temporary folder and compare with --out; write nothing")
    a = ap.parse_args(argv)
    files = {}
    manifest = build(files, a.apim_host.rstrip("/"), a.adapters_url.rstrip("/"))
    differences = []
    if a.check:
        for rel, text in files.items():
            path = os.path.join(a.out, *rel.split("/"))
            if not os.path.isfile(path): differences.append(f"missing: {rel}")
            elif read_text(path) != text: differences.append(f"differs: {rel}")
        if os.path.isdir(a.out):
            on_disk = {os.path.relpath(os.path.join(r, f), a.out).replace(os.sep, "/") for r, _, fs in os.walk(a.out) for f in fs}
            differences += [f"stale: {x}" for x in sorted(on_disk - set(files))]
    elif not problems:
        if os.path.basename(os.path.normpath(a.out)) != "out": problems.append("--out must name a folder called out (it is deleted before writing)")
        else: write_tree(a.out, files)
    print(json.dumps({"problems": problems, "differences": differences, "checks_passed": manifest["checks_passed"],
                      "agents": [(x["name"], x["instructions_words"], x["instructions_tokens_estimate"]) for x in manifest["agents"]],
                      "skills": len(manifest["skills"]), "tools": manifest["tools"], "servers": manifest["mcp_servers"], "outputs": len(manifest["outputs"]),
                      "pyyaml": yaml.__version__}, ensure_ascii=False, indent=1))
    return 1 if (problems or differences) else 0

if __name__ == "__main__":
    sys.exit(main())
