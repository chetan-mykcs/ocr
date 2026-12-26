"""End-to-end API, worker queue, FTS5 retrieval, citation, and export tests via FastAPI TestClient."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.main import create_app


def _wait_for_doc(client: TestClient, doc_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        resp = client.get(f"/api/v1/documents/{doc_id}/status")
        assert resp.status_code == 200
        last = resp.json()
        if last["status"] in ("completed", "completed_with_warnings", "failed"):
            return last
        time.sleep(0.15)
    raise AssertionError(f"Document {doc_id} did not finish processing in {timeout}s; last={last}")


def test_end_to_end_workspace_upload_query_citations_and_exports() -> None:
    app = create_app()
    with TestClient(app) as client:
        # 1. Health & capabilities
        health = client.get("/api/v1/system/health")
        assert health.status_code == 200
        health_data = health.json()
        assert health_data.get("status") in ("ok", "healthy")

        caps = client.get("/api/v1/system/capabilities")
        assert caps.status_code == 200
        caps_data = caps.json()
        assert caps_data.get("offline_runtime") is True or caps_data.get("offline_mode") is True

        # 2. Create workspace
        ws_resp = client.post("/api/v1/workspaces", json={"name": "Pytest E2E Workspace", "description": "Automated QA"})
        assert ws_resp.status_code == 201
        ws_id = ws_resp.json()["id"]

        try:
            # 3. Upload two text documents
            doc1_bytes = (
                "Invoice Number: INV-9001\n"
                "Vendor: Apex Logistics Pvt Ltd\n"
                "GSTIN: 27AABCU9603R1ZM\n"
                "Vehicle: MH12XY9876\n"
                "Total Amount: 12500.50 INR\n"
            ).encode("utf-8")
            doc2_bytes = (
                "Invoice Number: INV-9002\n"
                "Vendor: Deccan Freight LLP\n"
                "GSTIN: 29ABCDE1234F1Z5\n"
                "Vehicle: KA05MN4321\n"
                "Total Amount: 8400.00 INR\n"
            ).encode("utf-8")

            upload_resp = client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                files=[
                    ("files", ("invoice_9001.txt", doc1_bytes, "text/plain")),
                    ("files", ("invoice_9002.txt", doc2_bytes, "text/plain")),
                ],
            )
            assert upload_resp.status_code == 202
            upload_data = upload_resp.json()
            assert len(upload_data["documents"]) == 2
            doc1_id = upload_data["documents"][0]["id"]
            doc2_id = upload_data["documents"][1]["id"]

            # 4. Wait for background worker completion
            st1 = _wait_for_doc(client, doc1_id)
            st2 = _wait_for_doc(client, doc2_id)
            assert st1["status"] in ("completed", "completed_with_warnings")
            assert st2["status"] in ("completed", "completed_with_warnings")

            # 5. Verify extracted content endpoint
            c1 = client.get(f"/api/v1/documents/{doc1_id}/content")
            assert c1.status_code == 200
            c1_data = c1.json()
            assert c1_data["total_blocks"] >= 1
            assert any("INV-9001" in b["text"] for u in c1_data["units"] for b in u["blocks"])

            # 6. Single-doc scoped FTS5 query + evidence citation check
            q_single = client.post(
                "/api/v1/queries",
                json={
                    "workspace_id": ws_id,
                    "prompt": "Find GSTIN 27AABCU9603R1ZM and INV-9001",
                    "document_ids": [doc1_id],
                    "output_format": "answer",
                },
            )
            assert q_single.status_code == 200
            qs = q_single.json()
            assert qs["query_id"]
            assert len(qs["evidence"]) >= 1
            assert all(ev["document_id"] == doc1_id for ev in qs["evidence"])
            assert any("27AABCU9603R1ZM" in ev["text"] for ev in qs["evidence"])
            assert any(ev["page_number"] is not None for ev in qs["evidence"])

            # 7. Multi-doc FTS5 query
            q_multi = client.post(
                "/api/v1/queries",
                json={
                    "workspace_id": ws_id,
                    "prompt": "Show all invoices with GSTIN and Vehicle",
                    "output_format": "table",
                },
            )
            assert q_multi.status_code == 200
            qm = q_multi.json()
            hit_docs = {ev["document_id"] for ev in qm["evidence"]}
            assert doc1_id in hit_docs
            assert doc2_id in hit_docs

            # 8. Exports in all 5 formats (JSON/CSV/XLSX/MD/TXT)
            for fmt in ("json", "csv", "xlsx", "md", "txt"):
                exp_resp = client.post("/api/v1/exports", json={"query_id": qm["query_id"], "format": fmt})
                assert exp_resp.status_code == 201, f"Export failed for {fmt}: {exp_resp.text}"
                exp_id = exp_resp.json()["export_id"] if "export_id" in exp_resp.json() else exp_resp.json()["id"]
                dl_resp = client.get(f"/api/v1/exports/{exp_id}/download")
                assert dl_resp.status_code == 200
                assert len(dl_resp.content) > 0

            # 9. Missing value query returns explicit not-found (no fabrication)
            q_missing = client.post(
                "/api/v1/queries",
                json={
                    "workspace_id": ws_id,
                    "prompt": "Find nonexistent token ZZZQXW99998888",
                    "output_format": "answer",
                },
            )
            assert q_missing.status_code == 200
            qmiss = q_missing.json()
            assert len(qmiss["evidence"]) == 0
            ans_low = qmiss["answer"].lower()
            assert (
                "not found" in ans_low
                or "not_found" in ans_low
                or "no matching" in ans_low
                or "null" in ans_low
            )
        finally:
            # Cleanup test workspace and files
            client.delete(f"/api/v1/workspaces/{ws_id}")


def test_spatial_key_value_bbox_retrieval_and_noise_filtering(tmp_path: Path) -> None:
    """Verify generic inline + spatial bbox key-value pairing and single-token noise filtering."""
    from backend.app.database.db import DatabaseManager
    from backend.app.database.repositories import (
        DocumentContentRepository,
        DocumentRepository,
        WorkspaceRepository,
    )
    from backend.app.schemas.document import (
        ContentBlock,
        DocumentModel,
        DocumentStatus,
        DocumentUnit,
    )
    from backend.app.services.retrieval.hybrid import HybridRetriever

    db = DatabaseManager(db_path=tmp_path / "spatial_kv.db")
    db.init_schema()
    ws = WorkspaceRepository(db).create(name="Spatial KV WS")
    doc_id = "doc_spatial_01"
    DocumentRepository(db).create(
        doc_id=doc_id,
        workspace_id=ws["id"],
        original_filename="scan_receipt.pdf",
        stored_filename="doc_spatial_01.pdf",
        file_format="pdf",
        mime_type="application/pdf",
        size_bytes=1234,
        sha256="a" * 64,
        status=DocumentStatus.COMPLETED,
    )

    model = DocumentModel(
        document_id=doc_id,
        source_file="scan_receipt.pdf",
        format="pdf",
        units=[
            DocumentUnit(
                unit_id=f"{doc_id}_p1",
                unit_type="page",
                page_number=1,
                source_method="ocr",
                blocks=[
                    ContentBlock(
                        block_id=f"{doc_id}_p1_b1",
                        unit_id=f"{doc_id}_p1",
                        page_number=1,
                        text="Gross OFS Value",
                        bbox=[100.0, 100.0, 320.0, 130.0],
                        source_method="ocr",
                        confidence=0.95,
                    ),
                    ContentBlock(
                        block_id=f"{doc_id}_p1_b2",
                        unit_id=f"{doc_id}_p1",
                        page_number=1,
                        text="Total Tax Amount",
                        bbox=[100.0, 260.0, 300.0, 290.0],
                        source_method="ocr",
                        confidence=0.96,
                    ),
                    ContentBlock(
                        block_id=f"{doc_id}_p1_b3",
                        unit_id=f"{doc_id}_p1",
                        page_number=1,
                        text="4520.50",
                        bbox=[105.0, 302.0, 220.0, 332.0],
                        source_method="ocr",
                        confidence=0.99,
                    ),
                    ContentBlock(
                        block_id=f"{doc_id}_p1_b4",
                        unit_id=f"{doc_id}_p1",
                        page_number=1,
                        text="Invoice Number: INV-7788",
                        bbox=[100.0, 420.0, 450.0, 450.0],
                        source_method="ocr",
                        confidence=0.98,
                    ),
                ],
            ),
            DocumentUnit(
                unit_id=f"{doc_id}_p2",
                unit_type="page",
                page_number=2,
                source_method="ocr",
                blocks=[
                    ContentBlock(
                        block_id=f"{doc_id}_p2_b1",
                        unit_id=f"{doc_id}_p2",
                        page_number=2,
                        text="GR Number/Builty Number",
                        bbox=[993.21, 822.89, 1310.19, 857.08],
                        source_method="ocr",
                        confidence=0.99,
                    ),
                    ContentBlock(
                        block_id=f"{doc_id}_p2_b2",
                        unit_id=f"{doc_id}_p2",
                        page_number=2,
                        text="119202",
                        bbox=[1440.5, 822.89, 1532.08, 858.26],
                        source_method="ocr",
                        confidence=0.999,
                    ),
                ],
            ),
        ],
    )
    DocumentContentRepository(db).save_document_model(doc_id, ws["id"], model)

    retriever = HybridRetriever(db)

    # 1. Right-hand same-row bbox neighbor + noise filtering
    res_gr = retriever.search_and_answer(workspace_id=ws["id"], prompt="Find the GR Number value")
    assert "119202" in res_gr["answer"]
    assert "Gross OFS Value" not in res_gr["answer"]
    assert len(res_gr["evidence"]) == 1
    ev_vals = res_gr["structured_data"]["extracted_values"]
    assert len(ev_vals) == 1
    assert ev_vals[0]["value"] == "119202"
    assert ev_vals[0]["page_number"] == 2
    assert ev_vals[0]["label_block_id"] == f"{doc_id}_p2_b1"
    assert ev_vals[0]["value_block_id"] == f"{doc_id}_p2_b2"

    # 2. Below-block same-column fallback
    res_tax = retriever.search_and_answer(workspace_id=ws["id"], prompt="Find Total Tax Amount")
    assert "4520.50" in res_tax["answer"]

    # 3. Inline delimiter extraction
    res_inv = retriever.search_and_answer(workspace_id=ws["id"], prompt="Find Invoice Number")
    assert "INV-7788" in res_inv["answer"]

    # 4. Page filter restricts retrieval strictly to page 2 (page 1 INV-7788 excluded)
    res_p2 = retriever.search_and_answer(
        workspace_id=ws["id"],
        prompt="Find GR Number and Invoice Number",
        page_numbers=[2],
    )
    assert all(ev.page_number == 2 for ev in res_p2["evidence"])
    assert "119202" in res_p2["answer"]
    assert "INV-7788" not in res_p2["answer"]


def test_query_request_page_numbers_validation_and_timing_endpoints(monkeypatch) -> None:
    """Verify QueryRequest.page_numbers validation plus processing_time_ms and query_time_ms."""
    import pytest
    from pydantic import ValidationError

    from backend.app.schemas.document import QueryRequest
    import backend.app.api.v1.router as v1_router

    # Validator: deduplicates & sorts, normalizes empty list to None, rejects <= 0
    r1 = QueryRequest(workspace_id="ws_1", prompt="test", page_numbers=[5, 1, 3, 1])
    assert r1.page_numbers == [1, 3, 5]
    r2 = QueryRequest(workspace_id="ws_1", prompt="test", page_numbers=[])
    assert r2.page_numbers is None
    with pytest.raises(ValidationError):
        QueryRequest(workspace_id="ws_1", prompt="test", page_numbers=[0])
    with pytest.raises(ValidationError):
        QueryRequest(workspace_id="ws_1", prompt="test", page_numbers=[-2])

    # Keep this test fast & deterministic by disabling live LLM inside router
    class _DisabledLLM:
        def is_available(self) -> bool:
            return False

        def get_status(self) -> dict:
            return {"available": False, "runtime": None}

    monkeypatch.setattr(v1_router, "get_llm_engine", lambda: _DisabledLLM())

    app = create_app()
    with TestClient(app) as client:
        ws_id = client.post("/api/v1/workspaces", json={"name": "Timing & Pages WS"}).json()["id"]
        try:
            up = client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                files=[("files", ("timing_doc.txt", b"Invoice INV-5555 Amount 900.00\n", "text/plain"))],
            )
            assert up.status_code == 202
            doc_id = up.json()["documents"][0]["id"]
            st = _wait_for_doc(client, doc_id)
            assert st["status"] in ("completed", "completed_with_warnings")
            assert isinstance(st.get("processing_time_ms"), (int, float))
            assert st["processing_time_ms"] >= 0

            doc_info = client.get(f"/api/v1/documents/{doc_id}").json()
            assert isinstance(doc_info.get("processing_time_ms"), (int, float))
            assert doc_info["processing_time_ms"] >= 0

            q_resp = client.post(
                "/api/v1/queries",
                json={
                    "workspace_id": ws_id,
                    "prompt": "Find INV-5555",
                    "page_numbers": [1],
                    "output_format": "answer",
                },
            )
            assert q_resp.status_code == 200
            qd = q_resp.json()
            assert isinstance(qd.get("query_time_ms"), (int, float))
            assert qd["query_time_ms"] >= 0
            assert qd.get("pages_searched") == [1]

            q_get = client.get(f"/api/v1/queries/{qd['query_id']}").json()
            assert isinstance(q_get.get("query_time_ms"), (int, float))
            assert q_get.get("pages_searched") == [1]
        finally:
            client.delete(f"/api/v1/workspaces/{ws_id}")


