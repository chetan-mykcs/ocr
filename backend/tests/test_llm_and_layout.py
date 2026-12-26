"""Tests for LocalLLMEngine helpers, layout-preserving text grouping, prompt length limit, and capabilities."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.schemas.document import QueryRequest
from backend.app.services.llm.engine import (
    build_layout_text,
    extract_json_from_text,
    select_relevant_blocks,
    should_use_llm,
)


def test_query_request_allows_long_json_schema_prompt() -> None:
    long_prompt = "Extract the following JSON schema:\n" + ("{\"field\": \"value\"}\n" * 300)
    assert len(long_prompt) > 4300
    assert len(long_prompt) < 32000
    req = QueryRequest(workspace_id="ws_1", prompt=long_prompt, output_format="json")
    assert req.prompt == long_prompt


def test_build_layout_text_groups_rows_and_preserves_page_headers() -> None:
    blocks = [
        {"page_number": 5, "text": "119202", "bbox": [1440.5, 822.89, 1532.08, 858.26]},
        {"page_number": 5, "text": "GR Number/Builty Number", "bbox": [993.21, 822.89, 1310.19, 857.08]},
        {"page_number": 5, "text": "RAMJAN", "bbox": [900.0, 500.0, 1020.0, 530.0]},
        {"page_number": 5, "text": "DriverName", "bbox": [700.0, 501.0, 850.0, 531.0]},
        {"page_number": 5, "text": "RJ14GR4057", "bbox": [400.0, 500.0, 580.0, 530.0]},
        {"page_number": 5, "text": "Truck No.", "bbox": [200.0, 500.0, 340.0, 530.0]},
        {"page_number": 2, "text": "Summary Header", "bbox": [100.0, 100.0, 300.0, 130.0]},
    ]
    layout = build_layout_text(blocks, max_chars=4000)
    assert "=== PAGE 2 ===" in layout
    assert "=== PAGE 5 ===" in layout
    assert "Truck No. | RJ14GR4057 | DriverName | RAMJAN" in layout
    assert "GR Number/Builty Number | 119202" in layout
    # Page 2 must appear before Page 5
    assert layout.index("=== PAGE 2 ===") < layout.index("=== PAGE 5 ===")


def test_extract_json_from_text_handles_direct_fenced_and_wrapped() -> None:
    assert extract_json_from_text('{"ok": true, "count": 2}') == {"ok": True, "count": 2}
    assert extract_json_from_text('Here is output:\n```json\n{"gr_number": "119202"}\n```') == {"gr_number": "119202"}
    assert extract_json_from_text('Result: [{"a": 1}] done.') == [{"a": 1}]
    assert extract_json_from_text("no json here") is None


def test_should_use_llm_routing_heuristics() -> None:
    # Empty/whitespace prompts stay off LLM
    assert should_use_llm("", output_format="answer") is False
    assert should_use_llm("   ", output_format="answer") is False
    # All non-empty natural-language/structured prompts route to local LLM when available
    assert should_use_llm("Find the GR Number value", output_format="answer") is True
    assert should_use_llm("Search INV-9001", output_format="answer") is True
    assert should_use_llm("Return GR details", output_format="json") is True
    assert should_use_llm("Extract fields: {\"gr_number\": null}", output_format="answer") is True
    assert should_use_llm("Is invoice ka summary aur payment terms nikalo", output_format="answer") is True
    assert should_use_llm("A" * 200, output_format="answer") is True


def test_select_relevant_blocks_scores_and_limits_pages() -> None:
    blocks = [
        {"page_number": 1, "text": "Cover Page Logistics Company", "bbox": [10, 10, 200, 30]},
        {"page_number": 2, "text": "Terms and conditions apply to all shipments", "bbox": [10, 10, 200, 30]},
        {"page_number": 3, "text": "Gross OFS Value", "bbox": [10, 10, 200, 30]},
        {"page_number": 5, "text": "GR Number/Builty Number", "bbox": [100, 100, 300, 125]},
        {"page_number": 5, "text": "119202", "bbox": [350, 100, 450, 125]},
        {"page_number": 5, "text": "Truck No.", "bbox": [100, 140, 220, 165]},
        {"page_number": 5, "text": "RJ14GR4057", "bbox": [350, 140, 500, 165]},
    ]
    layout, selected_pages = select_relevant_blocks(
        blocks,
        'Extract "GR Number/Builty Number" and "Truck No." from this document',
        max_chars=2000,
        max_pages=2,
    )
    assert 5 in selected_pages
    assert len(selected_pages) <= 2
    assert "=== PAGE 5 ===" in layout
    assert "119202" in layout
    assert "RJ14GR4057" in layout


def test_capabilities_reports_llm_status_object() -> None:
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/system/capabilities")
        assert resp.status_code == 200
        data = resp.json()
        assert "llm" in data
        assert isinstance(data["llm"], dict)
        assert "available" in data["llm"]
        assert "runtime" in data["llm"]
