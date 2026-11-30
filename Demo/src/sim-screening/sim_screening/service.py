"""Orchestration of sim-screening: one transaction per request, every answer computed from the rows loaded inside it."""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Mapping

from tfdemo_common.hashing import evidence_hash
from tfdemo_common.redact import log_event
from tfdemo_common.sql import is_integrity_error

from . import engine, names, repository as repo
from .config import ScreeningConfig
from .db import Db, iso, jloads
from .goods import classify, hs_digits, rules_version
from .notify import ListNotifier

_LOG = logging.getLogger("tfdemo.screening")
DATASETS = ("vessel_registry", "port_codes", "country_risk", "commodity_prices")


class ScreeningError(Exception):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.detail = status, code, detail


class ScreeningService:
    def __init__(self, db: Db, config: ScreeningConfig, notifier: ListNotifier | None = None) -> None:
        self.db = db
        self.config = config
        self.notifier = notifier

    # ------------------------------------------------------------------ runs
    def submit(self, body: Mapping[str, Any], *, requested_by: str) -> dict[str, Any]:
        """``submit_screening``: idempotent on ``run_id``. An empty ``run_id`` starts a new run; an existing one returns its stored results (an unknown one is 404)."""
        inputs = {k: body.get(k) or [] for k in ("parties", "vessels", "ports", "goods")}
        return self._execute(presentation_ref=body["presentation_ref"], moment=repo.MOMENT_DB[body["screening_moment"]], run_id=body.get("run_id") or "", inputs=inputs,
                             requested_by=requested_by, create_if_missing=False)

    def rescreen(self, body: Mapping[str, Any], *, requested_by: str) -> dict[str, Any]:
        """Re-screen a presentation with the current lists: the inputs are the ones submitted, or the stored inputs of the last run of the presentation."""
        ref, moment = body["presentation_ref"], repo.MOMENT_DB[body["moment"]]
        inputs = None
        if body.get("subjects") is not None:
            inputs = {k: body["subjects"].get(k) or [] for k in ("parties", "vessels", "ports", "goods")}
        run_id = body.get("run_id") or ""
        if inputs is None:
            with self.db.tx() as cur:
                prior = repo.latest_input(cur, ref)
            if prior is None:
                raise ScreeningError(404, "NO_PRIOR_RUN")
            inputs = prior[1]
        result = self._execute(presentation_ref=ref, moment=moment, run_id=run_id, inputs=inputs, requested_by=requested_by, create_if_missing=True)
        with self.db.tx() as cur:
            run = repo.get_run(cur, result["run_id"])
        result = dict(result)
        result["overall_outcome"] = (run or {}).get("overall_outcome")
        result["moment"] = body["moment"]
        return result

    def _execute(self, *, presentation_ref: str, moment: str, run_id: str, inputs: dict[str, Any], requested_by: str, create_if_missing: bool) -> dict[str, Any]:
        for attempt in (1, 2):
            try:
                return self._execute_once(presentation_ref, moment, run_id, inputs, requested_by, create_if_missing)
            except Exception as exc:
                if attempt == 1 and run_id and is_integrity_error(exc):
                    continue                  # a concurrent request created the run first: read what it stored
                raise
        raise AssertionError("unreachable")

    def _execute_once(self, presentation_ref: str, moment: str, run_id: str, inputs: dict[str, Any], requested_by: str, create_if_missing: bool) -> dict[str, Any]:
        with self.db.tx() as cur:
            existing = repo.get_run(cur, run_id) if run_id else None
            if run_id and existing is None and not create_if_missing:
                raise ScreeningError(404, "RUN_NOT_FOUND")
            if existing is not None and existing["presentation_ref"] != presentation_ref:
                raise ScreeningError(409, "RUN_PRESENTATION_MISMATCH")
            if existing is not None and existing["status"] == "completed":
                return repo.run_response(cur, run_id)                       # idempotent: the stored answer, not a new computation
            if existing is not None:
                inputs = repo.get_input(cur, run_id) or inputs              # an earlier pending run replays its own inputs
            run_id = run_id or "SR-" + uuid.uuid4().hex[:12]
            data = repo.load_data(cur)
            now = self.db.now()
            if not data.config.engine_available:
                repo.upsert_run(cur, run_id=run_id, presentation_ref=presentation_ref, moment=moment, requested_by=requested_by, config=data.config, versions=data.versions,
                                status="running", overall=None, now=now, inputs=inputs, exists=existing is not None)
                log_event(_LOG, logging.WARNING, "screening_pending", run_id=run_id, reason="engine_unavailable")
                return repo.run_response(cur, run_id)                       # pending: never a pass
            outcome = engine.run_screening(inputs, data)
            repo.upsert_run(cur, run_id=run_id, presentation_ref=presentation_ref, moment=moment, requested_by=requested_by, config=data.config, versions=data.versions,
                            status="completed", overall=outcome.overall, now=now, inputs=inputs, value=outcome.value_amount, currency=outcome.value_currency, exists=existing is not None)
            repo.clear_results(cur, run_id)
            cfg = data.config
            for r in outcome.results:
                e = r.entry
                explain = {"role": r.role, "via": e.via if e else None, "components": e.components if e else {}, "submitted_text": e.submitted_text if e else None,
                           "matched_text": e.matched_text if e else None, "entry_name": e.entry_name if e else None, "identifier_match": bool(e and e.identifier_match),
                           "country_match": e.country_match if e else None, "confirmed": r.confirmed, "thresholds": {"match": cfg.match_threshold, "review": cfg.review_threshold}}
                hit = e is not None and r.outcome != "clear"
                repo.insert_result(cur, run_id=run_id, entity_ref=r.entity_ref, entity_type=r.entity_type, role=r.role, name=r.name, publisher=e.publisher if hit else None,
                                   list_version=e.version_no if hit else None, entry_ref=e.entry_ref if hit else None, score=r.score, outcome=r.outcome, flags_json=None, explain=explain)
            flags = [{"rule_id": f.rule_id, "title": f.title, "result": f.result, "facts": f.facts} for f in outcome.flags]
            route_explain = {"country_risk": {"route_to_edd": outcome.route_to_edd, "reasons": outcome.edd_reasons}, "rule_set_version": outcome.rule_set_version,
                             "goods": [{"goods_ref": c.goods_ref, "classes": c.classes, "needs_human": c.needs_human, "reasons": c.reasons} for c in outcome.classifications]}
            repo.insert_result(cur, run_id=run_id, entity_ref=None, entity_type=None, role="route", name=None, publisher=None, list_version=None, entry_ref=None, score=None,
                               outcome="review" if flags else "clear", flags_json=json.dumps(flags), explain=route_explain)
            log_event(_LOG, logging.INFO, "screening_completed", run_id=run_id, moment=moment, overall=outcome.overall, flags=len(flags))
            return repo.run_response(cur, run_id)

    # ------------------------------------------------------------------ reference data
    def reference(self, dataset: str, key: str) -> dict[str, Any]:
        if dataset not in DATASETS:
            raise ScreeningError(422, "UNKNOWN_DATASET")
        needle = key.strip()
        if not needle:
            raise ScreeningError(422, "KEY_REQUIRED")
        with self.db.tx() as cur:
            version, records = repo.reference_snapshot(cur, dataset)
        n_name, digits, upper = names.normalise_name(needle), hs_digits(needle), needle.upper()
        picked = []
        for rec in records:
            a = rec["attributes"]
            if dataset == "vessel_registry":
                known = [names.normalise_name(a["name"])] + [names.normalise_name(f) for f in (jloads(a.get("former_names_json"), []) or [])]
                hit = (digits and a["imo"] == digits) or (n_name and any(n_name in k for k in known))
            elif dataset == "port_codes":
                hit = a["locode"].upper() == upper or (n_name and n_name in names.normalise_name(a["name"]))
            elif dataset == "country_risk":
                hit = a["iso2"].upper() == upper
            else:
                code = hs_digits(a["hs_code"])
                hit = bool(digits) and (code.startswith(digits) or digits.startswith(code))
            if hit:
                picked.append({"record_id": rec["record_id"], "attributes": [{"name": k, "value": v} for k, v in sorted(a.items())]})
        return {"dataset": dataset, "dataset_version": version, "retrieved_at": iso(self.db.now()), "records": picked[: self.config.max_reference_records]}

    # ------------------------------------------------------------------ goods
    def classify_goods(self, body: Mapping[str, Any]) -> dict[str, Any]:
        ref = body["presentation_ref"]
        with self.db.tx() as cur:
            rules = repo.load_goods_rules(cur)
            version = rules_version(rules)
            now = self.db.now()
            out = []
            for g in body["goods"]:
                c = classify(g, rules)
                goods_sha = evidence_hash({"goods_ref": c.goods_ref, "description": c.description, "hs": sorted(c.hs_codes)})
                repo.save_goods_result(cur, presentation_ref=ref, goods_sha=goods_sha, goods_ref=c.goods_ref, excerpt=" ".join(c.description.split()[:12]), hs_code=c.primary_hs,
                                       classification=c.primary_class, rule_id=c.primary_rule_id, needs_human=c.needs_human, classes=c.classes, control_refs=c.control_list_refs, version=version, now=now)
                out.append({"goods_ref": c.goods_ref, "classes": c.classes, "control_list_refs": c.control_list_refs, "sharia_prohibited": c.sharia_prohibited, "needs_human": c.needs_human})
        return {"classification_version": version, "goods": out}

    def goods_classification(self, presentation_ref: str) -> dict[str, Any]:
        """``get_goods_classification``: the stored classification of the presentation; ``pending`` until ``classify_goods`` has run."""
        with self.db.tx() as cur:
            found = repo.goods_results(cur, presentation_ref)
        if not found:
            return {"status": "pending", "classification_version": "", "goods": []}
        return {"status": "complete", "classification_version": str(found[-1]["classification_version"] or ""),
                "goods": [{"goods_ref": str(r["goods_ref"] or ""), "untrusted_description_excerpt": str(r["description_excerpt"] or ""), "classes": jloads(r["classes_json"], []) or [],
                           "sharia_prohibited": "sharia_prohibited" in (jloads(r["classes_json"], []) or []), "needs_human": bool(r["needs_human"])} for r in found]}

    # ------------------------------------------------------------------ list administration (SC-8)
    def add_list_entry(self, body: Mapping[str, Any], *, actor_oid: str) -> dict[str, Any]:
        entry = dict(body["entry"])
        entry["entry_ref"] = entry.get("entry_ref") or "ADM-" + uuid.uuid4().hex[:8].upper()
        if not re.match(r"^[A-Za-z0-9._:-]{1,64}$", entry["entry_ref"]):
            raise ScreeningError(422, "INVALID_ENTRY_REF")
        entry["aliases"] = [a for a in entry.get("aliases") or [] if a.strip()]
        ids = entry.get("identifiers") or []
        entry["identifiers"] = {str(k): v for k, v in ids.items() if str(v).strip()} if isinstance(ids, dict) else [i for i in ids if i.strip()]
        entry["country"] = (entry.get("country") or "").upper() or None
        entry["script"] = entry.get("script") or "latin"
        try:
            with self.db.tx() as cur:
                result = repo.add_list_entry(cur, publisher=body["publisher"], entry=entry, now=self.db.now())
        except repo.NotFound:
            raise ScreeningError(404, "UNKNOWN_LIST") from None
        except ValueError as exc:
            raise ScreeningError(409, str(exc)) from None
        notified = False
        if self.notifier is not None:
            notified = self.notifier.list_changed(publisher=result["publisher"], version_no=result["version_no"], entry_ref=result["entry_ref"], changed_at=result["retrieved_at"])
        log_event(_LOG, logging.INFO, "list_entry_added", publisher=result["publisher"], version=result["version_no"], actor=actor_oid, workflow_notified=notified)
        result["workflow_notified"] = notified
        return result

    # ------------------------------------------------------------------ console (read only)
    def console(self, what: str, **kw: Any) -> Any:
        with self.db.tx() as cur:
            try:
                if what == "lists":
                    return {"lists": repo.console_lists(cur)}
                if what == "entries":
                    return {"entries": repo.console_entries(cur, kw["publisher"], kw["version_no"])}
                if what == "runs":
                    return {"runs": repo.console_runs(cur, kw.get("presentation_ref"))}
                if what == "run":
                    return repo.console_run_detail(cur, kw["run_id"])
                if what == "config":
                    return repo.console_config(cur)
                if what == "reference":
                    version, records = repo.reference_snapshot(cur, kw["dataset"])
                    return {"dataset": kw["dataset"], "dataset_version": version, "records": [{"record_id": r["record_id"], "attributes": r["attributes"]} for r in records]}
                if what == "goods":
                    return {"goods": [{"goods_ref": r["goods_ref"], "classes": jloads(r["classes_json"], []), "needs_human": bool(r["needs_human"]), "classification_version": r["classification_version"],
                                       "rule_id": r["rule_id"], "hs_code": r["hs_code"]} for r in repo.goods_results(cur, kw["presentation_ref"])]}
            except repo.NotFound:
                raise ScreeningError(404, "NOT_FOUND") from None
        raise ScreeningError(404, "NOT_FOUND")
