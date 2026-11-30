"""The ext/p06 schema file follows the folder rules (data/schema/README.md): guarded, idempotent, GO-split, append-only, and it only touches the doc schema."""

from __future__ import annotations

import re
from pathlib import Path

from tfdemo_common.sqlscript import split_batches

EXT = Path(__file__).resolve().parents[3] / "data" / "schema" / "ext" / "p06"


def test_ext_p06_files_are_guarded_go_split_and_stay_in_schema_doc():
    files = sorted(EXT.glob("*.sql"))
    assert files and re.match(r"^\d{3}_[a-z0-9_]+\.sql$", files[0].name)
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert text.rstrip().endswith("GO")
        for batch in split_batches(text):
            code = "\n".join(line.split("--")[0] for line in batch.splitlines())
            if re.search(r"\b(CREATE\s+TABLE|ALTER\s+TABLE)\b", code, re.I):
                assert re.search(r"IF\s+(OBJECT_ID|COL_LENGTH)\(", code, re.I), f"unguarded DDL in {f.name}"
            for obj in re.findall(r"(?:TABLE)\s+([A-Za-z_]+)\.", code, re.I):
                assert obj.lower() == "doc", f"{f.name} touches schema {obj}"
            assert not re.search(r"\b(DROP|TRUNCATE|DELETE)\b", code, re.I)


def test_every_column_the_repository_writes_exists_in_p04_or_the_ext_file():
    ext = (EXT / "001_doc_extraction_support.sql").read_text(encoding="utf-8")
    for col in ("scanned_at", "malware_signature", "shield_detail", "layout_error", "analysed_at", "present", "value_type", "currency", "unit", "calendar", "transliteration"):
        assert col in ext
    p04 = (Path(__file__).resolve().parents[3] / "data" / "schema" / "006_doc_documents.sql").read_text(encoding="utf-8")
    for col in ("value_text", "original_text", "translation_text", "bbox_json", "confidence", "reason_codes", "review_status", "layout_json", "source_sha256"):
        assert col in p04
