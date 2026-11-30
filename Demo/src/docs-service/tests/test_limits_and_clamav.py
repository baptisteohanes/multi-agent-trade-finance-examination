from __future__ import annotations

import pytest

from docs_service import limits
from docs_service.clamav import ClamdClient, ScanUnavailable, parse_reply
from docs_service.limits import IntakeRefused
from support import EICAR, PDF, FakeClamdServer


# ---------------------------------------------------------------------------------------------- upload containment (T8)
@pytest.mark.parametrize("ctype", ["application/pdf", "image/png", "image/jpeg", "image/tiff", "image/jpg", "application/pdf; charset=binary"])
def test_allow_list_accepts_the_four_types(ctype):
    assert limits.check_declared(ctype, 100, 1000) in limits.ALLOWED


@pytest.mark.parametrize("ctype", ["text/html", "application/zip", "application/octet-stream", "image/svg+xml", "application/x-msdownload", None, ""])
def test_everything_else_is_refused_before_a_byte_is_read(ctype):
    with pytest.raises(IntakeRefused) as e:
        limits.check_declared(ctype, 100, 1000)
    assert e.value.status == 415 and e.value.code == "UNSUPPORTED_TYPE"


def test_declared_size_over_the_cap_is_refused_from_the_header():
    with pytest.raises(IntakeRefused) as e:
        limits.check_declared("application/pdf", 1001, 1000)
    assert e.value.status == 413


def test_bytes_must_match_the_declared_type():
    assert limits.check_content(PDF, "application/pdf", 1000).size_bytes == len(PDF)
    with pytest.raises(IntakeRefused) as e:
        limits.check_content(b"MZ\x90\x00 this is an executable", "application/pdf", 1000)
    assert e.value.code == "TYPE_MISMATCH"
    with pytest.raises(IntakeRefused):
        limits.check_content(b"", "application/pdf", 1000)
    with pytest.raises(IntakeRefused) as e:
        limits.check_content(PDF + b"x" * 2000, "application/pdf", 1000)
    assert e.value.status == 413


# ---------------------------------------------------------------------------------------------- ClamAV INSTREAM on a real socket (INT-1)
def test_parse_reply():
    assert parse_reply("stream: OK\0").status == "clean"
    infected = parse_reply("stream: Eicar-Test-Signature FOUND\0")
    assert (infected.status, infected.signature) == ("infected", "Eicar-Test-Signature")
    assert parse_reply("INSTREAM size limit exceeded. ERROR\0").status == "error"
    assert parse_reply("").status == "error"


def test_clamd_client_streams_chunks_with_the_instream_framing():
    server = FakeClamdServer(b"stream: OK\0")
    result = ClamdClient("127.0.0.1", server.port, timeout_seconds=5).scan(PDF)
    assert result.status == "clean"
    assert server.received.startswith(b"zINSTREAM\0")
    assert server.received[len(b"zINSTREAM\0"):][:4] == len(PDF).to_bytes(4, "big")      # one chunk: length prefix then the data
    assert server.received.endswith((0).to_bytes(4, "big"))                              # zero-length chunk terminates the stream


def test_clamd_client_reports_a_signature_for_the_eicar_string():
    server = FakeClamdServer(b"stream: Eicar-Test-Signature FOUND\0")
    result = ClamdClient("127.0.0.1", server.port, timeout_seconds=5).scan(EICAR)
    assert (result.status, result.signature) == ("infected", "Eicar-Test-Signature")


def test_clamd_client_fails_closed_when_the_daemon_is_unreachable():
    with pytest.raises(ScanUnavailable):
        ClamdClient("127.0.0.1", 1, timeout_seconds=0.5).scan(PDF)


def test_clamd_version_exposes_the_signature_date():
    server = FakeClamdServer()
    info = ClamdClient("127.0.0.1", server.port, timeout_seconds=5).info()
    assert info.signature_date == "Fri Nov 14 08:21:03 2026" and info.version.startswith("ClamAV 1.4.2")


# ---------------------------------------------------------------------------------------------- INT-1: the real ClamAV rule for the EICAR string
def test_the_fake_scanner_follows_the_real_clamav_rule_for_eicar():
    """Real ClamAV flags EICAR only as the whole file (trailing whitespace allowed) or as a contained file; never after an arbitrary prefix."""
    from support import FakeClam, eicar_in_pdf, eicar_in_pdf_missed_by_clamav, is_eicar_to_clamav
    old_seeded_form = b"%PDF-1.4\n" + EICAR + b"\n%%EOF\n"                       # the 84-byte INT-1 file of the failed run: real ClamAV said clean
    assert not is_eicar_to_clamav(old_seeded_form) and FakeClam().scan(old_seeded_form).status == "clean"
    assert not is_eicar_to_clamav(b"prefix" + EICAR) and not is_eicar_to_clamav(PDF + EICAR)
    assert is_eicar_to_clamav(EICAR) and is_eicar_to_clamav(EICAR + b"\r\n \t")  # the whole file, trailing whitespace allowed
    embedded = eicar_in_pdf()
    assert FakeClam().scan(embedded).status == "infected" and FakeClam().scan(embedded).signature == "Eicar-Test-Signature"
    missed = eicar_in_pdf_missed_by_clamav()                                      # the INT-1 file of the second failed run: clean on real ClamAV 1.5.5
    assert EICAR in missed and FakeClam().scan(missed).status == "clean"


def test_the_fake_scanner_mimics_the_two_clamav_pdf_parser_quirks():
    """Quirk 1: the stream starts at the first ``stream`` substring of the object. Quirk 2: ``/Length 68 /Name`` is read as an indirect reference and ignored."""
    from support import _pdf_stream_contents, is_eicar_to_clamav

    def pdf_obj(dictionary: bytes) -> bytes:
        return b"%PDF-1.7\n5 0 obj\n" + dictionary + b"\nstream\n" + EICAR + b"\nendstream\nendobj\n%%EOF\n"

    fixed = pdf_obj(b"<< /Type /EmbeddedFile /Params << /Size 68 >> /Length 68>>")
    assert _pdf_stream_contents(fixed) == [EICAR] and is_eicar_to_clamav(fixed)
    assert is_eicar_to_clamav(pdf_obj(b"<< /Length 68/Type /EmbeddedFile >>"))                                  # no space after the digits: honoured
    assert is_eicar_to_clamav(pdf_obj(b"<< /Type /EmbeddedFile /Subtype /application#2Foctet-#73tream /Length 68>>"))   # escaped name: no early "stream"
    quirk1 = pdf_obj(b"<< /Type /EmbeddedFile /Subtype /application#2Foctet-stream /Length 68>>")
    assert not is_eicar_to_clamav(quirk1) and EICAR not in _pdf_stream_contents(quirk1)                         # the stream starts inside the dictionary
    quirk2 = pdf_obj(b"<< /Type /EmbeddedFile /Length 68 /Params << /Size 68 >> >>")
    assert _pdf_stream_contents(quirk2) == [EICAR + b"\n"] and not is_eicar_to_clamav(quirk2)                   # length ignored: 69 bytes extracted
    assert not is_eicar_to_clamav(pdf_obj(b"<< /Type /EmbeddedFile /Length 68 >>"))                              # a space before ">>" is also not trusted


def test_an_embedded_stream_is_detected_only_when_its_decoded_content_is_exactly_eicar():
    import zlib

    from support import is_eicar_to_clamav

    def pdf_with(header: bytes, body: bytes) -> bytes:
        return b"%PDF-1.7\n1 0 obj\n<< /Type /EmbeddedFile " + header + b">>\nstream\n" + body + b"\nendstream\nendobj\n%%EOF\n"

    assert is_eicar_to_clamav(pdf_with(b"/Length 68", EICAR))
    assert is_eicar_to_clamav(pdf_with(b"/Filter /FlateDecode", zlib.compress(EICAR)))           # decoded content is what counts
    assert not is_eicar_to_clamav(pdf_with(b"/Length 74", b"prefix" + EICAR))                     # a prefix inside the stream is not EICAR either
    assert not is_eicar_to_clamav(b"<< /Type /EmbeddedFile /Length 68 >>\nstream\n" + EICAR + b"\nendstream")   # not a PDF: only a whole file counts
    assert not is_eicar_to_clamav(PDF)
