"""Unit tests for Phase 2 validation, parsing, chunking, embeddings, FAISS, BM25, and RRF."""

import io
import math
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from app.core.exceptions import (
    ExternalServicePermanentError,
    ExternalServiceRateLimitError,
    PayloadTooLargeError,
    ValidationAppError,
)
from app.core.logging import sanitize_log_text
from app.retrieval.bm25_store import Bm25IndexStore, tokenize_for_bm25
from app.retrieval.embeddings import GeminiEmbeddingProvider
from app.retrieval.faiss_store import FaissIndexStore, IndexCompatibilityError
from app.retrieval.hybrid_retriever import compute_rrf_fusion
from app.services.chunking_service import ChunkingService
from app.services.document_parser import DocumentParser
from app.services.file_validation_service import FileValidationService, sanitize_filename
from app.services.storage_service import LocalStorageService
from docx import Document as DocxBuilder
from fastapi import UploadFile
from google.genai import errors as genai_errors
from starlette.datastructures import Headers


def _make_upload_file(filename: str, content: bytes, content_type: str) -> UploadFile:
    headers = Headers({"content-type": content_type})
    return UploadFile(filename=filename, file=io.BytesIO(content), headers=headers)


def _make_docx_bytes() -> bytes:
    doc = DocxBuilder()
    doc.add_heading("Operations Policy", level=1)
    doc.add_paragraph("Employees must obtain approval before deploying production hotfixes.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Role"
    table.cell(0, 1).text = "Access"
    table.cell(1, 0).text = "Admin"
    table.cell(1, 1).text = "Full"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_minimal_pdf_bytes(text: str = "Hello Copilot PDF Page One") -> bytes:
    safe_text = text.replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        (
            b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n"
        ),
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >>\nstream\n".encode("latin-1")
            + stream
            + b"\nendstream endobj\n"
        ),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("latin-1")
    )
    return bytes(out)


def test_filename_sanitization_and_storage_path_traversal_blocked(tmp_path: Path) -> None:
    assert sanitize_filename("../../etc/passwd.txt") == "passwd.txt"
    assert sanitize_filename("C:\\Users\\evil\\my report (final).pdf") == "my_report_final_.pdf"

    storage = LocalStorageService(tmp_path)
    with pytest.raises(ValueError):
        storage.save_bytes("../escape.txt", b"bad")

    key = f"users/{uuid.uuid4()}/{uuid.uuid4()}.txt"
    storage.save_bytes(key, b"safe content")
    assert storage.exists(key) is True
    assert storage.read_bytes(key) == b"safe content"
    storage.delete(key)
    assert storage.exists(key) is False


@pytest.mark.asyncio
async def test_file_validation_accepts_valid_and_rejects_bad_uploads() -> None:
    validator = FileValidationService(max_upload_size_mb=1)

    valid_txt = await validator.validate_upload(
        _make_upload_file("notes.txt", b"Operational SOP checklist.", "text/plain")
    )
    assert valid_txt.file_type == "txt"
    assert len(valid_txt.sha256_checksum) == 64

    valid_docx = await validator.validate_upload(
        _make_upload_file(
            "policy.docx",
            _make_docx_bytes(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    )
    assert valid_docx.file_type == "docx"

    # Unsupported extension
    with pytest.raises(ValidationAppError):
        await validator.validate_upload(
            _make_upload_file("run.exe", b"MZ", "application/octet-stream")
        )

    # Empty file
    with pytest.raises(ValidationAppError):
        await validator.validate_upload(_make_upload_file("empty.txt", b"", "text/plain"))

    # Oversized file (> 1 MB)
    with pytest.raises(PayloadTooLargeError):
        await validator.validate_upload(
            _make_upload_file("big.txt", b"a" * (1024 * 1024 + 5), "text/plain")
        )

    # Fake PDF magic bytes
    with pytest.raises(ValidationAppError):
        await validator.validate_upload(
            _make_upload_file("fake.pdf", b"not actually a pdf", "application/pdf")
        )

    # Fake DOCX missing word/document.xml
    fake_zip = io.BytesIO()
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr("hello.txt", "hi")
    with pytest.raises(ValidationAppError):
        await validator.validate_upload(
            _make_upload_file(
                "fake.docx",
                fake_zip.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        )

    # Binary NUL bytes disguised as TXT
    with pytest.raises(ValidationAppError):
        await validator.validate_upload(
            _make_upload_file("binary.txt", b"hello\x00world", "text/plain")
        )


def test_parsers_and_sentence_chunker_preserve_metadata() -> None:
    parser = DocumentParser()
    chunker = ChunkingService(chunk_size_chars=250, chunk_overlap_chars=40)

    # PDF page preservation
    pdf_segments = parser.parse(
        file_type="pdf",
        content=_make_minimal_pdf_bytes("Incident escalation requires L2 review."),
    )
    assert pdf_segments[0].page_number == 1
    assert "Incident escalation" in pdf_segments[0].text

    # DOCX section + table preservation
    docx_segments = parser.parse(file_type="docx", content=_make_docx_bytes())
    assert docx_segments[0].section_title == "Operations Policy"
    assert "Admin | Full" in docx_segments[0].text

    # CSV header preservation across row batches
    csv_bytes = b"service,owner,sla\nauth,platform,99.9\nsearch,genai,99.5\n"
    csv_segments = parser.parse(file_type="csv", content=csv_bytes)
    assert "Columns: service, owner, sla" in csv_segments[0].text
    assert "service: auth" in csv_segments[0].text

    # Chunker sentence splitting
    long_text = " ".join(f"Sentence number {i} explains a company policy." for i in range(25))
    txt_segments = parser.parse(file_type="txt", content=long_text.encode("utf-8"))
    chunks = chunker.chunk_segments(txt_segments)
    assert len(chunks) > 1
    assert all(chunk.chunk_text.strip() for chunk in chunks)
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))


def test_gemini_embedding_provider_batches_retries_and_normalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = MagicMock()
    calls: list[dict[str, object]] = []

    def fake_embed_content(*, model: str, contents: list[str], config: object) -> object:
        calls.append({"model": model, "contents": contents, "config": config})
        if len(calls) == 1:
            raise genai_errors.APIError(429, {"error": {"message": "rate limited"}}, None)
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[3.0, 4.0, 0.0, 0.0]) for _ in contents]
        )

    fake_client.models.embed_content.side_effect = fake_embed_content
    monkeypatch.setattr("app.retrieval.embeddings.genai.Client", lambda **_: fake_client)
    monkeypatch.setattr("app.retrieval.embeddings.time.sleep", lambda _s: None)

    provider = GeminiEmbeddingProvider(
        api_key="dummy-key-for-unit-test",
        model_name="gemini-embedding-001",
        dimension=4,
        batch_size=2,
        max_retries=2,
    )
    vectors = provider.embed_documents(["chunk 1", "chunk 2", "chunk 3"])
    assert len(vectors) == 3
    # L2 normalized [3, 4, 0, 0] -> [0.6, 0.8, 0.0, 0.0]
    assert math.isclose(vectors[0][0], 0.6, rel_tol=1e-4)
    assert math.isclose(vectors[0][1], 0.8, rel_tol=1e-4)

    # Dimension mismatch raises ExternalServicePermanentError (not retried)
    fake_client.models.embed_content.side_effect = lambda **_: SimpleNamespace(
        embeddings=[SimpleNamespace(values=[1.0, 2.0])]
    )
    with pytest.raises(ExternalServicePermanentError):
        provider.embed_query("test query")


def test_gemini_rate_limit_respects_retry_delay_and_preserves_prior_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = MagicMock()
    sleep_delays: list[float] = []
    batch_calls: list[list[str]] = []

    def fake_embed_content(*, model: str, contents: list[str], config: object) -> object:
        batch_calls.append(list(contents))
        # Batch 0 succeeds; batch 1 hits 429 once with retryDelay=18s, then succeeds.
        if len(batch_calls) == 2:
            raise genai_errors.APIError(
                429,
                {
                    "error": {
                        "code": 429,
                        "message": "Quota exceeded. Please retry in 18.2s.",
                        "details": [
                            {
                                "@type": "type.googleapis.com/google.rpc.RetryInfo",
                                "retryDelay": "18s",
                            }
                        ],
                    }
                },
                None,
            )
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[1.0, 0.0, 0.0, 0.0]) for _ in contents]
        )

    fake_client.models.embed_content.side_effect = fake_embed_content
    monkeypatch.setattr("app.retrieval.embeddings.genai.Client", lambda **_: fake_client)
    monkeypatch.setattr(
        "app.retrieval.embeddings.time.sleep",
        lambda sec: sleep_delays.append(float(sec)),
    )

    provider = GeminiEmbeddingProvider(
        api_key="dummy-key-for-unit-test",
        dimension=4,
        batch_size=2,
        max_retries=3,
        max_rate_limit_wait_seconds=65,
    )
    vectors = provider.embed_documents(["c1", "c2", "c3", "c4"])
    assert len(vectors) == 4
    # Batch 0 was NOT re-executed after batch 1 hit 429: 3 total calls.
    assert len(batch_calls) == 3
    assert sleep_delays == [19.0]


def test_gemini_permanent_error_and_programming_bug_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = MagicMock()
    sleep_delays: list[float] = []
    monkeypatch.setattr("app.retrieval.embeddings.genai.Client", lambda **_: fake_client)
    monkeypatch.setattr(
        "app.retrieval.embeddings.time.sleep",
        lambda sec: sleep_delays.append(float(sec)),
    )

    fake_client.models.embed_content.side_effect = genai_errors.APIError(
        403, {"error": {"code": 403, "message": "API key invalid"}}, None
    )
    provider = GeminiEmbeddingProvider(
        api_key="dummy-key-for-unit-test",
        dimension=4,
        batch_size=2,
        max_retries=3,
    )
    with pytest.raises(ExternalServicePermanentError):
        provider.embed_documents(["hello"])
    assert fake_client.models.embed_content.call_count == 1
    assert sleep_delays == []

    # Unexpected programming errors propagate directly instead of being masked as provider outage
    fake_client.models.embed_content.reset_mock()
    fake_client.models.embed_content.side_effect = TypeError("unexpected internal bug")
    with pytest.raises(TypeError):
        provider.embed_documents(["hello"])
    assert fake_client.models.embed_content.call_count == 1

    # Exhausting 429 retries raises ExternalServiceRateLimitError carrying retry_after_seconds
    fake_client.models.embed_content.side_effect = genai_errors.APIError(
        429, {"error": {"code": 429, "message": "Please retry in 24s."}}, None
    )
    with pytest.raises(ExternalServiceRateLimitError) as exc_info:
        provider.embed_documents(["hello"])
    assert exc_info.value.retry_after_seconds == 24.0


def test_sanitize_log_text_scrubs_google_api_keys() -> None:
    raw = "Failed request with key AIzaSyDummyKeyValue1234567890abcd and Bearer tok123"
    cleaned = sanitize_log_text(raw)
    assert "AIzaSy" not in cleaned
    assert "tok123" not in cleaned
    assert "[REDACTED_API_KEY]" in cleaned
    assert "Bearer [REDACTED]" in cleaned


def test_faiss_store_isolation_persistence_removal_and_compatibility(tmp_path: Path) -> None:
    store = FaissIndexStore(base_dir=tmp_path, redis_url=None)
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    store.add_vectors(
        owner_user_id=user_a,
        faiss_ids=[101, 102],
        vectors=[[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]],
        provider="gemini",
        model="gemini-embedding-001",
        dimension=4,
    )
    store.add_vectors(
        owner_user_id=user_b,
        faiss_ids=[201],
        vectors=[[0.0, 0.0, 1.0, 0.0]],
        provider="gemini",
        model="gemini-embedding-001",
        dimension=4,
    )

    # Reload from fresh store instance to prove disk persistence
    reloaded = FaissIndexStore(base_dir=tmp_path, redis_url=None)
    hits_a = reloaded.search(
        owner_user_id=user_a,
        query_vector=[1.0, 0.0, 0.0, 0.0],
        top_k=5,
        provider="gemini",
        model="gemini-embedding-001",
        dimension=4,
    )
    assert hits_a[0][0] == 101
    assert all(fid in (101, 102) for fid, _ in hits_a)

    # Incompatible embedding dimension/model raises IndexCompatibilityError instead of mixing
    with pytest.raises(IndexCompatibilityError):
        reloaded.add_vectors(
            owner_user_id=user_a,
            faiss_ids=[103],
            vectors=[[1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]],
            provider="gemini",
            model="other-model",
            dimension=8,
        )

    # Vector deletion removes ID 101 cleanly
    reloaded.remove_vectors(owner_user_id=user_a, faiss_ids=[101])
    after_remove = reloaded.search(
        owner_user_id=user_a,
        query_vector=[1.0, 0.0, 0.0, 0.0],
        top_k=5,
        provider="gemini",
        model="gemini-embedding-001",
        dimension=4,
    )
    assert [fid for fid, _ in after_remove] == [102]


def test_bm25_store_and_rrf_fusion(tmp_path: Path) -> None:
    assert tokenize_for_bm25("Error ERR-401 in Auth!") == ["error", "err", "401", "in", "auth"]

    bm25 = Bm25IndexStore(base_dir=tmp_path, redis_url=None)
    user_id = uuid.uuid4()
    assert bm25.search(owner_user_id=user_id, query="anything", top_k=5) == []

    c1, c2, c3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    bm25.rebuild_for_user(
        owner_user_id=user_id,
        chunk_records=[
            (c1, "Rotate JWT refresh tokens on every request."),
            (c2, "ERR-401 indicates an expired access token."),
            (c3, "Postgres migrations run via Alembic."),
        ],
    )
    kw_hits = bm25.search(owner_user_id=user_id, query="ERR-401 token", top_k=2)
    assert kw_hits[0][0] == c2

    fused = compute_rrf_fusion(
        vector_ranked_chunk_ids=[c1, c2],
        keyword_ranked_chunk_ids=[c2, c3],
        rrf_k=60,
    )
    # c2 appears in both lists (rank 2 vector + rank 1 keyword) -> highest RRF score and 'hybrid'
    assert fused[0][0] == c2
    assert fused[0][2] == "hybrid"
    assert math.isclose(fused[0][1], (1 / 62) + (1 / 61), rel_tol=1e-6)
