"""SQL access of docs-service (schema ``doc``; the service's own contained user holds SELECT, INSERT, UPDATE, DELETE on it).

Portable SQL only (``?`` parameters, no T-SQL specific syntax, GUIDs and instants generated in Python) so the same statements run against SQL Server through
pyodbc and, in unit tests, against SQLite with the same table and column names. No health or liveness route calls this module.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Sequence

from tfdemo_common.sql import is_integrity_error, rows_as_dicts, transaction


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _guid(value: Any) -> str:
    return str(value).lower()


class FieldsLocked(Exception):
    """The workflow has frozen the extracted fields (the examination input); no review is written any more."""


@dataclass(frozen=True)
class DocumentRow:
    document_id: str
    presentation_ref: str
    sha256: str
    blob_container: str
    blob_name: str
    declared_type: str
    language_hint: str | None
    content_type: str
    size_bytes: int
    page_count: int | None
    malware_status: str
    prompt_shield_status: str
    layout_status: str
    intake_source: str
    malware_signature: str | None = None


_DOC_COLUMNS = (
    "document_id, presentation_ref, sha256, blob_container, blob_name, declared_type, language_hint, content_type, size_bytes, page_count, "
    "malware_status, prompt_shield_status, layout_status, intake_source, malware_signature"
)


def _doc(row: Sequence[Any]) -> DocumentRow:
    return DocumentRow(
        _guid(row[0]), row[1], str(row[2]).strip(), row[3], row[4], row[5], row[6], row[7], int(row[8]),
        None if row[9] is None else int(row[9]), row[10], row[11], row[12], row[13], row[14],
    )


class DocsRepository:
    def __init__(self, connect: Callable[[], Any], *, clock: Callable[[], datetime] | None = None, new_id: Callable[[], str] | None = None) -> None:
        self._connect = connect
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._new_id = new_id or (lambda: str(uuid.uuid4()))

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        connection = self._connect()
        try:
            with transaction(connection) as cursor:
                yield cursor
        finally:
            try:
                connection.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ documents
    def insert_document(
        self, *, presentation_ref: str, sha256: str, blob_name: str, declared_type: str, language_hint: str | None, content_type: str,
        size_bytes: int, intake_source: str, created_by_oid: str | None, container: str = "docs",
    ) -> tuple[DocumentRow, bool]:
        """Insert, or return the existing row of the same file in the same presentation (idempotent re-registration). Returns ``(row, created)``."""
        with self._tx() as cur:
            cur.execute(f"SELECT {_DOC_COLUMNS} FROM doc.document WHERE presentation_ref = ? AND sha256 = ?", (presentation_ref, sha256))
            existing = cur.fetchone()
            if existing:
                return _doc(existing), False
            document_id = self._new_id()
            try:
                cur.execute(
                    "INSERT INTO doc.document (document_id, presentation_ref, sha256, blob_container, blob_name, declared_type, language_hint, content_type, "
                    "size_bytes, intake_source, created_at, created_by_oid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (document_id, presentation_ref, sha256, container, blob_name, declared_type, language_hint, content_type, size_bytes, intake_source,
                     _stamp(self._clock()), created_by_oid),
                )
            except Exception as exc:
                if not is_integrity_error(exc):
                    raise
                cur.execute(f"SELECT {_DOC_COLUMNS} FROM doc.document WHERE presentation_ref = ? AND sha256 = ?", (presentation_ref, sha256))
                return _doc(cur.fetchone()), False
            cur.execute(f"SELECT {_DOC_COLUMNS} FROM doc.document WHERE document_id = ?", (document_id,))
            return _doc(cur.fetchone()), True

    def get_document(self, document_id: str) -> DocumentRow | None:
        with self._tx() as cur:
            cur.execute(f"SELECT {_DOC_COLUMNS} FROM doc.document WHERE document_id = ?", (_guid(document_id),))
            row = cur.fetchone()
            return _doc(row) if row else None

    def list_documents(self, presentation_ref: str) -> list[DocumentRow]:
        with self._tx() as cur:
            cur.execute(f"SELECT {_DOC_COLUMNS} FROM doc.document WHERE presentation_ref = ? ORDER BY created_at, document_id", (presentation_ref,))
            return [_doc(r) for r in cur.fetchall()]

    def record_scan(self, document_id: str, status: str, signature: str | None) -> None:
        with self._tx() as cur:
            cur.execute("UPDATE doc.document SET malware_status = ?, malware_signature = ?, scanned_at = ? WHERE document_id = ?",
                        (status, signature, _stamp(self._clock()), _guid(document_id)))

    def record_layout(self, document_id: str, *, status: str, page_count: int | None, error: str | None = None) -> None:
        with self._tx() as cur:
            cur.execute("UPDATE doc.document SET layout_status = ?, page_count = COALESCE(?, page_count), layout_error = ?, analysed_at = ? WHERE document_id = ?",
                        (status, page_count, error, _stamp(self._clock()), _guid(document_id)))

    def record_shield(self, document_id: str, status: str, detail: str | None) -> None:
        with self._tx() as cur:
            cur.execute("UPDATE doc.document SET prompt_shield_status = ?, shield_detail = ? WHERE document_id = ?", (status, detail, _guid(document_id)))

    # ------------------------------------------------------------------ layout pages
    def replace_layout_pages(self, document_id: str, source_sha256: str, pages: Sequence[dict[str, Any]]) -> None:
        with self._tx() as cur:
            cur.execute("DELETE FROM doc.layout_page WHERE document_id = ?", (_guid(document_id),))
            for page in pages:
                cur.execute(
                    "INSERT INTO doc.layout_page (document_id, page_number, width, height, unit, layout_json, source_sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_guid(document_id), int(page["page"]), page.get("width"), page.get("height"), page.get("unit"),
                     json.dumps(page, ensure_ascii=False, separators=(",", ":")), source_sha256),
                )

    def get_layout_pages(self, document_id: str, page_from: int, page_to: int) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute("SELECT layout_json FROM doc.layout_page WHERE document_id = ? AND page_number >= ? AND page_number <= ? ORDER BY page_number",
                        (_guid(document_id), page_from, page_to))
            return [json.loads(r[0]) for r in cur.fetchall()]

    def layout_page_count(self, document_id: str) -> int:
        with self._tx() as cur:
            cur.execute("SELECT COUNT(*) FROM doc.layout_page WHERE document_id = ?", (_guid(document_id),))
            return int(cur.fetchone()[0])

    # ------------------------------------------------------------------ field catalogue
    def catalogue_rows(self, version: str) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute("SELECT field_id, document_type, label, data_type, required FROM doc.field_catalogue WHERE catalogue_version = ?", (version,))
            return rows_as_dicts(cur)

    def load_catalogue(self, version: str, fields: Sequence[dict[str, Any]]) -> int:
        """Insert-if-absent of the rows of ``fields-v1`` (docs-service owns the table; the seed loads the same rows, so a re-run changes nothing)."""
        added = 0
        with self._tx() as cur:
            for f in fields:
                cur.execute("SELECT 1 FROM doc.field_catalogue WHERE catalogue_version = ? AND field_id = ? AND document_type = ?",
                            (version, f["field_id"], f["document_type"]))
                if cur.fetchone():
                    continue
                cur.execute(
                    "INSERT INTO doc.field_catalogue (catalogue_version, field_id, document_type, label, data_type, required, definition_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (version, f["field_id"], f["document_type"], f["label"], f["value_type"], int(f.get("required", 0)), json.dumps(f, ensure_ascii=False)),
                )
                added += 1
        return added

    # ------------------------------------------------------------------ extraction
    def slot_for(self, presentation_ref: str, step_id: str, *, agent_version: str, catalogue_version: str, run_id: str | None) -> str:
        """The one extraction slot of a presentation and step (created on the first save of the step)."""
        with self._tx() as cur:
            cur.execute("SELECT extraction_id FROM doc.extraction_result WHERE presentation_ref = ? AND step_id = ?", (presentation_ref, step_id))
            row = cur.fetchone()
            if row:
                return _guid(row[0])
            extraction_id = self._new_id()
            try:
                cur.execute(
                    "INSERT INTO doc.extraction_result (extraction_id, presentation_ref, step_id, agent_version, catalogue_version, run_id, schema_valid, status, result_sha256, submitted_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (extraction_id, presentation_ref, step_id, agent_version, catalogue_version, run_id, 0, "rejected", "0" * 64, _stamp(self._clock())),
                )
            except Exception as exc:
                if not is_integrity_error(exc):
                    raise
                cur.execute("SELECT extraction_id FROM doc.extraction_result WHERE presentation_ref = ? AND step_id = ?", (presentation_ref, step_id))
                return _guid(cur.fetchone()[0])
            return extraction_id

    def has_reviews(self, document_id: str) -> bool:
        with self._tx() as cur:
            cur.execute(
                "SELECT 1 FROM doc.field_review r JOIN doc.extracted_field f ON f.extracted_field_id = r.extracted_field_id WHERE f.document_id = ?",
                (_guid(document_id),),
            )
            return cur.fetchone() is not None

    def save_document_extraction(
        self, *, extraction_id: str, presentation_ref: str, document_id: str, document_type: str, detected_type: str, accepted: bool,
        payload_sha256: str, fields: Sequence[dict[str, Any]], errors: Sequence[dict[str, Any]], notes: str,
    ) -> None:
        """Record one call. An accepted save replaces the document's earlier fields; a rejected save stores no fields and keeps the earlier accepted ones."""
        with self._tx() as cur:
            if accepted:
                # an accepted save replaces every earlier field of this document (the service refuses the save once a field has been reviewed), whichever step stored it
                cur.execute("DELETE FROM doc.extracted_field WHERE document_id = ?", (_guid(document_id),))
                for f in fields:
                    cur.execute(
                        "INSERT INTO doc.extracted_field (extracted_field_id, extraction_id, presentation_ref, document_id, field_id, page_number, value_text, original_text, "
                        "translation_text, bbox_json, confidence, reason_codes, review_status, present, value_type, currency, unit, calendar, transliteration) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (self._new_id(), extraction_id, presentation_ref, _guid(document_id), f["field_id"], f.get("page") if f["present"] else None,
                         f["value"] if f["present"] else None, f["original_text"] if f["present"] else None, f.get("translation") or None,
                         json.dumps(f["bbox"]) if f.get("bbox") else None, f["confidence"], (f.get("reason_codes") or "")[:200] or None, "pending", int(bool(f["present"])),
                         f["value_type"], (f.get("currency") or None), (f.get("unit") or None), f.get("calendar"), f.get("transliteration") or None),
                    )
            cur.execute("DELETE FROM doc.extraction_document WHERE extraction_id = ? AND document_id = ?", (extraction_id, _guid(document_id)))
            cur.execute(
                "INSERT INTO doc.extraction_document (extraction_id, document_id, document_type, detected_type, status, schema_valid, payload_sha256, field_count, error_count, errors_json, notes, saved_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (extraction_id, _guid(document_id), document_type, detected_type, "accepted" if accepted else "rejected", int(accepted), payload_sha256, len(fields), len(errors),
                 json.dumps(list(errors), ensure_ascii=False) if errors else None, notes or None, _stamp(self._clock())),
            )
            cur.execute("SELECT document_id, status, payload_sha256 FROM doc.extraction_document WHERE extraction_id = ? ORDER BY document_id", (extraction_id,))
            docs = cur.fetchall()
            accepted_docs = [d for d in docs if d[1] == "accepted"]
            digest = hashlib.sha256("|".join(f"{_guid(d[0])}:{d[2]}" for d in accepted_docs).encode()).hexdigest()
            all_ok = bool(docs) and len(accepted_docs) == len(docs)
            cur.execute("UPDATE doc.extraction_result SET status = ?, schema_valid = ?, result_sha256 = ?, submitted_at = ? WHERE extraction_id = ?",
                        ("accepted" if accepted_docs else "rejected", int(all_ok), digest, _stamp(self._clock()), extraction_id))

    def extraction_saved(self, presentation_ref: str, document_id: str, extraction_id: str) -> bool:
        with self._tx() as cur:
            cur.execute(
                "SELECT 1 FROM doc.extraction_document d JOIN doc.extraction_result r ON r.extraction_id = d.extraction_id "
                "WHERE r.presentation_ref = ? AND d.document_id = ? AND d.extraction_id = ? AND d.status = 'accepted'",
                (presentation_ref, _guid(document_id), _guid(extraction_id)),
            )
            return cur.fetchone() is not None

    def fields_of_presentation(self, presentation_ref: str) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                "SELECT f.document_id, f.field_id, f.present, f.value_type, f.value_text, f.currency, f.calendar, f.confidence FROM doc.extracted_field f "
                "JOIN doc.extraction_result r ON r.extraction_id = f.extraction_id WHERE f.presentation_ref = ? ORDER BY f.document_id, f.field_id",
                (presentation_ref,),
            )
            return rows_as_dicts(cur)

    # ------------------------------------------------------------------ per-field review
    _FIELD_COLUMNS = (
        "f.extracted_field_id, f.extraction_id, f.presentation_ref, f.document_id, f.field_id, f.page_number, f.value_text, f.original_text, f.translation_text, f.transliteration, "
        "f.bbox_json, f.confidence, f.reason_codes, f.review_status, f.reviewed_by_oid, f.reviewed_at, f.present, f.value_type, f.currency, f.unit, f.calendar, "
        "(SELECT COUNT(*) FROM doc.field_review r WHERE r.extracted_field_id = f.extracted_field_id) AS review_count"
    )

    def review_rows(self, presentation_ref: str, document_id: str | None = None) -> list[dict[str, Any]]:
        """Every stored field of the presentation (optionally of one document) with its review state; ``review_count`` is the number of review rows of the field."""
        sql = f"SELECT {self._FIELD_COLUMNS} FROM doc.extracted_field f WHERE f.presentation_ref = ?"
        params: list[Any] = [presentation_ref]
        if document_id is not None:
            sql += " AND f.document_id = ?"
            params.append(_guid(document_id))
        with self._tx() as cur:
            cur.execute(sql + " ORDER BY f.document_id, f.field_id", tuple(params))
            rows = rows_as_dicts(cur)
        for r in rows:
            r["document_id"], r["extraction_id"], r["extracted_field_id"] = _guid(r["document_id"]), _guid(r["extraction_id"]), _guid(r["extracted_field_id"])
        return rows

    # the workflow freezes the examination input when it accepts ``fields_review_complete``: ``wf.v_case_state.fields_locked`` (a dbo-owned view; this service holds SELECT on it and nothing else of ``wf``)
    @staticmethod
    def _locked(cur: Any, presentation_ref: str) -> bool:
        """True when the workflow has locked the fields of the presentation. A presentation the workflow does not know has nothing to lock. A failed read raises: the review fails closed."""
        cur.execute("SELECT fields_locked FROM wf.v_case_state WHERE presentation_ref = ?", (presentation_ref,))
        row = cur.fetchone()
        return row is not None and bool(row[0])

    def fields_locked(self, presentation_ref: str) -> bool:
        with self._tx() as cur:
            return self._locked(cur, presentation_ref)

    def get_field(self, extracted_field_id: str) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute(f"SELECT {self._FIELD_COLUMNS} FROM doc.extracted_field f WHERE f.extracted_field_id = ?", (_guid(extracted_field_id),))
            rows = rows_as_dicts(cur)
        if not rows:
            return None
        r = rows[0]
        r["document_id"], r["extraction_id"], r["extracted_field_id"] = _guid(r["document_id"]), _guid(r["extraction_id"]), _guid(r["extracted_field_id"])
        return r

    def accepted_extractions(self, presentation_ref: str) -> dict[str, dict[str, Any]]:
        """``document_id -> {document_type, extraction_id, saved_at}`` of the latest accepted save of each document of the presentation."""
        with self._tx() as cur:
            cur.execute(
                "SELECT d.document_id, d.document_type, d.extraction_id, d.saved_at FROM doc.extraction_document d JOIN doc.extraction_result r ON r.extraction_id = d.extraction_id "
                "WHERE r.presentation_ref = ? AND d.status = 'accepted' ORDER BY d.saved_at, d.extraction_id",
                (presentation_ref,),
            )
            found = rows_as_dicts(cur)
        return {_guid(r["document_id"]): {"document_type": r["document_type"], "extraction_id": _guid(r["extraction_id"]), "saved_at": r["saved_at"]} for r in found}

    def apply_review(
        self, extracted_field_id: str, *, action: str, new_value: str | None, currency: str | None, unit: str | None, calendar: str | None,
        reviewer_oid: str, reviewer_upn: str, note: str | None,
    ) -> dict[str, Any] | None:
        """One review action, atomically: the review row (append only) and the field's new status (and value, on an edit). Returns the field as it is after the action."""
        status = {"confirm": "confirmed", "edit": "edited", "reject": "rejected"}[action]
        at = _stamp(self._clock())
        with self._tx() as cur:
            cur.execute("SELECT presentation_ref, value_text FROM doc.extracted_field WHERE extracted_field_id = ?", (_guid(extracted_field_id),))
            row = cur.fetchone()
            if row is None:
                return None
            if self._locked(cur, row[0]):                                # re-checked in the transaction of the write: a lock set meanwhile wins
                raise FieldsLocked()
            previous = hashlib.sha256((row[1] or "").encode("utf-8")).hexdigest()
            cur.execute(
                "INSERT INTO doc.field_review (review_id, extracted_field_id, presentation_ref, reviewer_oid, reviewer_upn, action, previous_value_sha256, new_value, note, reviewed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self._new_id(), _guid(extracted_field_id), row[0], _guid(reviewer_oid), reviewer_upn, action, previous, new_value if action == "edit" else None, note, at),
            )
            if action == "edit":
                cur.execute(
                    "UPDATE doc.extracted_field SET review_status = ?, reviewed_by_oid = ?, reviewed_at = ?, value_text = ?, present = 1, "
                    "currency = COALESCE(?, currency), unit = COALESCE(?, unit), calendar = COALESCE(?, calendar) WHERE extracted_field_id = ?",
                    (status, _guid(reviewer_oid), at, new_value, currency, unit, calendar, _guid(extracted_field_id)),
                )
            else:
                cur.execute("UPDATE doc.extracted_field SET review_status = ?, reviewed_by_oid = ?, reviewed_at = ? WHERE extracted_field_id = ?",
                            (status, _guid(reviewer_oid), at, _guid(extracted_field_id)))
        return self.get_field(extracted_field_id)

    def review_history(self, extracted_field_id: str) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                "SELECT review_id, reviewer_oid, reviewer_upn, action, previous_value_sha256, new_value, note, reviewed_at FROM doc.field_review WHERE extracted_field_id = ? ORDER BY reviewed_at, review_id",
                (_guid(extracted_field_id),),
            )
            return rows_as_dicts(cur)
