"""Offline rule-based QueryPlanner and SQLite FTS5 HybridRetriever.

Operates 100% locally with zero external network calls, zero arbitrary SQL,
and graceful keyword-only mode when embeddings/LLM are not yet loaded.
"""

from __future__ import annotations

import re
from typing import Any

from backend.app.database import DatabaseManager, DocumentContentRepository, DocumentRepository, get_db
from backend.app.schemas.document import DocumentStatus, EvidenceRef, QueryPlan

_QUOTED_RE = re.compile(r'"([^"]+)"')
_GSTIN_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.IGNORECASE)
_VEHICLE_RE = re.compile(r"\b[A-Z]{2}\s?[0-9]{1,2}\s?[A-Z]{1,3}\s?[0-9]{4}\b", re.IGNORECASE)
_INVOICE_ID_RE = re.compile(r"\b(?:INV|INVOICE|BILL|PO|REF|DOC|VCH|REC)[-/]?[0-9][0-9A-Z-]{1,}\b", re.IGNORECASE)
_DATE_RE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b")
_WORD_RE = re.compile(r"[A-Za-z0-9\u0900-\u097F][A-Za-z0-9\u0900-\u097F_.-]*")

_STOP_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "in", "on", "at", "to", "for", "of", "with", "by", "from", "as", "into",
    "and", "or", "but", "not", "this", "that", "these", "those", "it", "its",
    "all", "any", "every", "each", "some", "me", "my", "our", "your", "their",
    "what", "which", "who", "whom", "whose", "where", "when", "why", "how",
    "find", "show", "get", "give", "list", "extract", "search", "tell",
    "return", "display", "uploaded", "document", "documents", "doc", "docs",
    "file", "files", "pdf", "pdfs", "json", "csv", "xlsx", "excel", "markdown",
    "txt", "text", "plain", "answer", "please", "occurrences", "occurrence",
    "mention", "mentions", "contain", "contains", "about", "there", "here",
    "value", "values", "field", "fields", "detail", "details", "info",
    "information", "check", "read", "fetch", "pull", "look",
})

_ENTITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("invoice_number", re.compile(r"\binvoice\s*(?:no|num|number|id)?\b", re.IGNORECASE)),
    ("invoice_date", re.compile(r"\binvoice\s*date\b", re.IGNORECASE)),
    ("gstin", re.compile(r"\bgstin\b|\bgst\s*(?:no|number)\b", re.IGNORECASE)),
    ("vehicle_number", re.compile(r"\bvehicle\s*(?:no|num|number|reg|registration)?\b", re.IGNORECASE)),
    ("owner_name", re.compile(r"\bowner\s*name\b|\bowner\b", re.IGNORECASE)),
    ("registration_date", re.compile(r"\bregistration\s*date\b", re.IGNORECASE)),
    ("taxable_amount", re.compile(r"\btaxable\s*(?:amount|value)\b", re.IGNORECASE)),
    ("grand_total", re.compile(r"\bgrand\s*total\b|\btotal\s*amount\b|\btotal\b", re.IGNORECASE)),
    ("cgst", re.compile(r"\bcgst\b", re.IGNORECASE)),
    ("sgst", re.compile(r"\bsgst\b", re.IGNORECASE)),
    ("igst", re.compile(r"\bigst\b", re.IGNORECASE)),
    ("salary", re.compile(r"\bsalary\b|\bcompensation\b", re.IGNORECASE)),
    ("designation", re.compile(r"\bdesignation\b|\brole\b|\btitle\b", re.IGNORECASE)),
    ("employee_name", re.compile(r"\bemployee\b|\bemployees\b", re.IGNORECASE)),
    ("payment_terms", re.compile(r"\bpayment\s*terms\b|\bpayment\b", re.IGNORECASE)),
    ("penalty_clause", re.compile(r"\bpenalty\b|\bliquidated\s*damages\b", re.IGNORECASE)),
    ("obligations", re.compile(r"\bobligation\b|\bobligations\b", re.IGNORECASE)),
]


class QueryPlanner:
    """Deterministic, rule-based offline query planner (no LLM, no arbitrary SQL)."""

    def plan(
        self,
        prompt: str,
        *,
        document_ids: list[str] | None = None,
        output_format: str = "answer",
    ) -> QueryPlan:
        text = (prompt or "").strip()
        lower = text.lower()

        # Intent classification
        if any(w in lower for w in ("compare", "comparison", "difference", "inconsistenc")):
            intent = "compare"
        elif "table" in lower and any(w in lower for w in ("extract", "all", "every", "return")):
            intent = "table_extraction"
        elif any(w in lower for w in ("summarize", "summary", "overview")):
            intent = "summarize"
        elif any(w in lower for w in ("extract", "list")):
            intent = "structured_extraction"
        else:
            intent = "search"

        # Exact-match terms (highest precision)
        exact_terms: list[str] = []
        seen_exact: set[str] = set()

        def _add_exact(val: str) -> None:
            cleaned = val.strip()
            if cleaned and cleaned.lower() not in seen_exact:
                seen_exact.add(cleaned.lower())
                exact_terms.append(cleaned)

        for q in _QUOTED_RE.findall(text):
            _add_exact(q)
        for g in _GSTIN_RE.findall(text):
            _add_exact(g.upper())
        for v in _VEHICLE_RE.findall(text):
            _add_exact(re.sub(r"\s+", "", v).upper())
        for inv in _INVOICE_ID_RE.findall(text):
            _add_exact(inv.upper())
        for d in _DATE_RE.findall(text):
            _add_exact(d)

        # Entities
        entities: list[str] = [
            name for name, pattern in _ENTITY_PATTERNS if pattern.search(text)
        ]

        # Keywords (preserve order, remove stop words)
        keywords: list[str] = []
        seen_kw: set[str] = set()
        for tok in _WORD_RE.findall(text):
            low = tok.lower()
            if low in _STOP_WORDS or len(low) < 2:
                continue
            if low not in seen_kw:
                seen_kw.add(low)
                keywords.append(tok)

        # Ensure entity terms help search even if phrased generally
        if not keywords and not exact_terms:
            keywords = [w for w in _WORD_RE.findall(text) if len(w) >= 2][:10]

        scope = "selected_documents" if document_ids is not None else "all_workspace"
        if document_ids is not None and len(document_ids) == 1:
            scope = "single_document"

        return QueryPlan(
            intent=intent,
            scope=scope,
            entities=entities,
            exact_terms=exact_terms,
            keywords=keywords[:24],
            keyword_search=True,
            vector_search=False,
            output_format=(output_format or "answer").lower(),
            require_evidence=True,
            missing_value_policy="null",
            document_ids=document_ids,
        )


_PUNCT_ONLY_RE = re.compile(r"^[\s:;=|\-–—_/.,]+$")
_INLINE_KV_RE = re.compile(r"^\s*([^:=\n]{1,100}?)\s*[:=]\s*(\S.*?)\s*$")
_INLINE_DASH_KV_RE = re.compile(r"^\s*([^-\n]{2,80}?)\s+[-–—]\s+(\S.*?)\s*$")


def _is_valid_bbox(bbox: Any) -> bool:
    return (
        isinstance(bbox, (list, tuple))
        and len(bbox) == 4
        and all(isinstance(v, (int, float)) for v in bbox)
    )


def _has_alnum(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def _clean_kv_text(text: str) -> str:
    return re.sub(r"^[\s:;=|\-–—]+|[\s,;]+$", "", (text or "").strip())


def _extract_inline_kv(text: str, keywords: list[str]) -> tuple[str, str] | None:
    """Extract (label, value) from a single block when separated by :, =, or ' - '."""
    raw = (text or "").strip()
    if not raw or "\n" in raw and len(raw) > 220:
        return None
    for line in raw.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        m = _INLINE_KV_RE.match(line_s) or _INLINE_DASH_KV_RE.match(line_s)
        if not m:
            continue
        label, value = _clean_kv_text(m.group(1)), _clean_kv_text(m.group(2))
        if not label or not value or not _has_alnum(value):
            continue
        if not keywords or any(kw.lower() in label.lower() for kw in keywords):
            return label, value
    return None


def _find_spatial_kv_neighbor(
    label_block: dict[str, Any],
    page_blocks: list[dict[str, Any]],
) -> tuple[dict[str, Any], str] | None:
    """Find the closest value block to the right (same row) or below (same column) using bbox geometry."""
    lb = label_block.get("bbox")
    if not _is_valid_bbox(lb):
        return None
    lx1, ly1, lx2, ly2 = (float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3]))
    lh = max(ly2 - ly1, 1.0)
    lyc = (ly1 + ly2) / 2.0
    lbid = label_block.get("block_id")

    max_right_gap = max(lh * 15.0, 400.0)
    right_candidates: list[tuple[float, dict[str, Any]]] = []
    below_candidates: list[tuple[float, float, dict[str, Any]]] = []

    for cand in page_blocks:
        if cand.get("block_id") == lbid:
            continue
        ctext = (cand.get("text") or "").strip()
        if not ctext or _PUNCT_ONLY_RE.match(ctext) or not _has_alnum(ctext):
            continue
        cb = cand.get("bbox")
        if not _is_valid_bbox(cb):
            continue
        cx1, cy1, cx2, cy2 = (float(cb[0]), float(cb[1]), float(cb[2]), float(cb[3]))
        ch = max(cy2 - cy1, 1.0)
        cyc = (cy1 + cy2) / 2.0

        # Same-row right-hand neighbor
        if abs(cyc - lyc) <= 0.65 * max(lh, ch) and cx1 >= lx2 - 8.0:
            gap = cx1 - lx2
            if gap <= max_right_gap:
                right_candidates.append((gap, cand))
            continue

        # Fallback: immediately below in the same column
        vgap = cy1 - ly2
        overlap = min(lx2, cx2) - max(lx1, cx1)
        min_w = max(min(lx2 - lx1, cx2 - cx1), 1.0)
        if -4.0 <= vgap <= max(lh * 2.5, 80.0) and (overlap > 0 or overlap >= -0.15 * min_w):
            horiz_offset = abs(((lx1 + lx2) / 2.0) - ((cx1 + cx2) / 2.0))
            below_candidates.append((vgap, horiz_offset, cand))

    if right_candidates:
        right_candidates.sort(key=lambda t: t[0])
        return right_candidates[0][1], "right_neighbor"
    if below_candidates:
        below_candidates.sort(key=lambda t: (t[0], t[1]))
        return below_candidates[0][2], "below_neighbor"
    return None


class HybridRetriever:
    """Scoped keyword & exact-match retriever backed by SQLite FTS5.

    Gracefully operates in keyword-only mode when embeddings/LLM are unavailable.
    """

    def __init__(self, db: DatabaseManager | None = None) -> None:
        self.db = db or get_db()
        self.content_repo = DocumentContentRepository(self.db)
        self.doc_repo = DocumentRepository(self.db)
        self.planner = QueryPlanner()

    def search_and_answer(
        self,
        *,
        workspace_id: str,
        prompt: str,
        document_ids: list[str] | None = None,
        page_numbers: list[int] | None = None,
        output_format: str = "answer",
        top_k: int = 12,
    ) -> dict[str, Any]:
        """Plan query, inspect doc readiness, execute scoped FTS5 search, and build evidence."""
        plan = self.planner.plan(prompt, document_ids=document_ids, output_format=output_format)
        allowed_pages: set[int] | None = (
            {int(p) for p in page_numbers if int(p) >= 1}
            if page_numbers
            else None
        )

        # Determine which documents are indexed vs not yet processed / failed
        all_ws_docs = self.doc_repo.list_by_workspace(workspace_id)
        if document_ids is not None:
            allowed = set(document_ids)
            scoped_docs = [d for d in all_ws_docs if d["id"] in allowed]
        else:
            scoped_docs = all_ws_docs

        indexed_statuses = {
            DocumentStatus.COMPLETED.value,
            DocumentStatus.COMPLETED_WITH_WARNINGS.value,
        }
        ready_docs = [d for d in scoped_docs if d["status"] in indexed_statuses]
        pending_docs = [d for d in scoped_docs if d["status"] not in indexed_statuses]

        documents_searched = [d["id"] for d in ready_docs]
        documents_pending = [d["id"] for d in pending_docs]
        pending_details = [
            {
                "document_id": d["id"],
                "filename": d["original_filename"],
                "status": d["status"],
                "error_message": d.get("error_message"),
            }
            for d in pending_docs
        ]

        warnings: list[str] = []
        if pending_docs:
            warnings.append(
                f"{len(pending_docs)} document(s) in scope are not yet indexed and were skipped."
            )

        if not ready_docs:
            if pending_docs:
                answer = (
                    "No indexed documents are available to search yet. "
                    f"{len(pending_docs)} document(s) are currently unprocessed or failed: "
                    + ", ".join(f"{d['original_filename']} ({d['status']})" for d in pending_docs)
                    + "."
                )
            else:
                answer = "No documents found in the selected scope. Upload documents first."
            return {
                "plan": plan,
                "answer": answer,
                "structured_data": {
                    "found": False,
                    "reason": "not_processed" if pending_docs else "no_documents",
                    "matches": [],
                    "documents_searched": [],
                    "documents_pending": pending_details,
                },
                "evidence": [],
                "documents_searched": [],
                "documents_pending": documents_pending,
                "pending_details": pending_details,
                "mode": "keyword_offline",
                "warnings": warnings,
            }

        # Execute scoped FTS5 search
        hits_by_block: dict[str, dict[str, Any]] = {}
        target_doc_ids = documents_searched

        # 1. Exact-match terms first (high boost)
        if plan.exact_terms:
            exact_query_str = " ".join(f'"{t}"' for t in plan.exact_terms)
            for hit in self.content_repo.search_fts(
                workspace_id,
                exact_query_str,
                document_ids=target_doc_ids,
                limit=top_k * 4 if allowed_pages else top_k * 2,
                operator="OR",
            ):
                if allowed_pages is not None and hit.get("page_number") not in allowed_pages:
                    continue
                hit_copy = dict(hit)
                text_low = (hit_copy.get("text") or "").lower()
                exact_hits = sum(1 for t in plan.exact_terms if t.lower() in text_low)
                if exact_hits > 0:
                    hit_copy["score"] = round(float(hit_copy.get("score") or 0.0) + 10.0 * exact_hits, 6)
                    hit_copy["exact_match"] = True
                hits_by_block[hit_copy["block_id"]] = hit_copy

        # 2. Keyword OR search
        if plan.keywords:
            kw_query_str = " ".join(plan.keywords)
            for hit in self.content_repo.search_fts(
                workspace_id,
                kw_query_str,
                document_ids=target_doc_ids,
                limit=top_k * 4 if allowed_pages else top_k * 2,
                operator="OR",
            ):
                if allowed_pages is not None and hit.get("page_number") not in allowed_pages:
                    continue
                bid = hit["block_id"]
                if bid not in hits_by_block:
                    hits_by_block[bid] = dict(hit)

        # Fallback: direct substring scan inside scoped docs if exact term contains punctuation FTS tokenized away
        if not hits_by_block and plan.exact_terms:
            for d in ready_docs:
                for blk in self.content_repo.get_blocks(d["id"]):
                    if allowed_pages is not None and blk.get("page_number") not in allowed_pages:
                        continue
                    btxt = blk.get("text") or ""
                    if any(t.lower() in btxt.lower() for t in plan.exact_terms):
                        hits_by_block[blk["block_id"]] = {
                            "block_id": blk["block_id"],
                            "document_id": d["id"],
                            "workspace_id": workspace_id,
                            "unit_id": blk.get("unit_id"),
                            "page_number": blk.get("page_number"),
                            "block_type": blk.get("block_type"),
                            "source_file": d["original_filename"],
                            "text": btxt,
                            "snippet": btxt[:260],
                            "bbox": blk.get("bbox"),
                            "source_method": blk.get("source_method"),
                            "confidence": blk.get("confidence"),
                            "score": 15.0,
                            "exact_match": True,
                        }

        # Score deterministically: boost exact terms, contiguous phrase, and keyword coverage
        phrase_re: re.Pattern[str] | None = None
        if len(plan.keywords) >= 2:
            phrase_pattern = r"\s+".join(re.escape(k) for k in plan.keywords)
            phrase_re = re.compile(phrase_pattern, re.IGNORECASE)

        kw_lowers = [k.lower() for k in plan.keywords]
        for h in hits_by_block.values():
            text_val = h.get("text") or ""
            text_low = text_val.lower()
            kw_hits = sum(
                1 for kw in kw_lowers if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text_low)
                or kw in text_low
            )
            phrase_match = bool(phrase_re and phrase_re.search(text_val))
            exact_match = bool(h.get("exact_match"))
            coverage = (kw_hits / len(kw_lowers)) if kw_lowers else 0.0

            bonus = 0.0
            if phrase_match:
                bonus += 15.0
            if kw_hits >= 2:
                bonus += 2.0 * kw_hits
            bonus += 4.0 * coverage

            h["keyword_hits"] = kw_hits
            h["keyword_coverage"] = round(coverage, 3)
            h["phrase_match"] = phrase_match
            h["score"] = round(float(h.get("score") or 0.0) + bonus, 6)

        all_candidates = sorted(
            hits_by_block.values(),
            key=lambda h: float(h.get("score") or 0.0),
            reverse=True,
        )

        # Filter weak single-token noise hits when strong multi-token / exact / phrase hits exist
        if len(kw_lowers) >= 2:
            strong_hits = [
                h for h in all_candidates
                if h.get("exact_match") or h.get("phrase_match") or int(h.get("keyword_hits") or 0) >= 2
            ]
            if strong_hits:
                all_candidates = strong_hits

        ranked = all_candidates[:top_k]

        # Generic inline + spatial bbox key-value neighbor extraction for matched label blocks
        page_blocks_cache: dict[tuple[str, int | None], list[dict[str, Any]]] = {}
        extracted_values: list[dict[str, Any]] = []
        kv_by_block: dict[str, dict[str, Any]] = {}

        for h in ranked:
            doc_id = h["document_id"]
            page_no = h.get("page_number")
            text_val = (h.get("text") or "").strip()
            if not text_val or len(text_val) > 160:
                continue

            inline = _extract_inline_kv(text_val, plan.keywords)
            if inline is not None:
                lbl, val = inline
                kv_entry = {
                    "label": lbl,
                    "value": val,
                    "document_id": doc_id,
                    "document_name": h.get("source_file") or doc_id,
                    "page_number": page_no,
                    "label_block_id": h["block_id"],
                    "value_block_id": h["block_id"],
                    "source_method": h.get("source_method"),
                    "confidence": h.get("confidence"),
                    "bbox": h.get("bbox"),
                    "relation": "inline",
                }
                extracted_values.append(kv_entry)
                kv_by_block[h["block_id"]] = kv_entry
                continue

            # Only look for spatial neighbor on short, label-like blocks without a trailing value
            if len(text_val) <= 100 and _is_valid_bbox(h.get("bbox")):
                cache_key = (doc_id, page_no)
                if cache_key not in page_blocks_cache:
                    page_blocks_cache[cache_key] = self.content_repo.get_blocks(doc_id, page_number=page_no)
                neighbor = _find_spatial_kv_neighbor(h, page_blocks_cache[cache_key])
                if neighbor is not None:
                    val_block, relation = neighbor
                    val_text = _clean_kv_text(val_block.get("text") or "")
                    if val_text and _has_alnum(val_text):
                        kv_entry = {
                            "label": _clean_kv_text(text_val),
                            "value": val_text,
                            "document_id": doc_id,
                            "document_name": h.get("source_file") or doc_id,
                            "page_number": page_no,
                            "label_block_id": h["block_id"],
                            "value_block_id": val_block.get("block_id"),
                            "source_method": val_block.get("source_method") or h.get("source_method"),
                            "confidence": val_block.get("confidence") if val_block.get("confidence") is not None else h.get("confidence"),
                            "bbox": val_block.get("bbox") or h.get("bbox"),
                            "relation": relation,
                        }
                        extracted_values.append(kv_entry)
                        kv_by_block[h["block_id"]] = kv_entry

        evidence_refs: list[EvidenceRef] = []
        for h in ranked:
            kv = kv_by_block.get(h["block_id"])
            ev_text = f"{kv['label']}: {kv['value']}" if kv and kv["relation"] != "inline" else (h.get("text") or h.get("snippet") or "")
            val_status = (
                "exact_matched"
                if h.get("exact_match")
                else ("key_value_matched" if kv else "source_matched")
            )
            evidence_refs.append(
                EvidenceRef(
                    document_id=h["document_id"],
                    source_file=h.get("source_file") or h["document_id"],
                    page_number=h.get("page_number"),
                    unit_id=h.get("unit_id"),
                    block_id=kv["value_block_id"] if kv and kv["relation"] != "inline" else h.get("block_id"),
                    bbox=kv["bbox"] if kv and kv["bbox"] is not None else h.get("bbox"),
                    text=ev_text,
                    source_method=h.get("source_method"),
                    confidence=kv["confidence"] if kv and kv["confidence"] is not None else h.get("confidence"),
                    score=float(h.get("score") or 0.0),
                    validation_status=val_status,
                )
            )

        if not evidence_refs:
            warnings.append("No matching passages found in indexed documents.")
            answer = (
                f"Not found in the {len(ready_docs)} indexed document(s) searched "
                "(offline keyword mode; no values were fabricated)."
            )
            if pending_docs:
                answer += (
                    f" Note: {len(pending_docs)} document(s) are not yet processed and were not searched."
                )
            structured = {
                "found": False,
                "reason": "not_found",
                "entities_requested": plan.entities,
                "exact_terms": plan.exact_terms,
                "extracted_values": [],
                "matches": [],
                "documents_searched": documents_searched,
                "documents_pending": pending_details,
            }
        else:
            summary_lines: list[str] = []
            if extracted_values:
                summary_lines.append(
                    f"Found {len(extracted_values)} extracted value(s) across "
                    f"{len({kv['document_id'] for kv in extracted_values})} of {len(ready_docs)} indexed document(s) "
                    "(offline keyword mode):"
                )
                for idx, kv in enumerate(extracted_values[:8], start=1):
                    loc = f"p.{kv['page_number']}" if kv.get("page_number") is not None else "doc"
                    summary_lines.append(f"[{idx}] {kv['label']}: {kv['value']} ({kv['document_name']}, {loc})")
            else:
                summary_lines.append(
                    f"Found {len(evidence_refs)} matching evidence passage(s) across "
                    f"{len({e.document_id for e in evidence_refs})} of {len(ready_docs)} indexed document(s) "
                    "(offline keyword mode):"
                )
                for idx, ev in enumerate(evidence_refs[:8], start=1):
                    loc = f"p.{ev.page_number}" if ev.page_number is not None else "doc"
                    excerpt = ev.text.replace("\n", " ").strip()
                    if len(excerpt) > 220:
                        excerpt = excerpt[:217] + "..."
                    summary_lines.append(f"[{idx}] {ev.source_file} ({loc}): {excerpt}")
            if len(evidence_refs) > 8:
                summary_lines.append(f"... and {len(evidence_refs) - 8} more citation(s) in the Evidence panel.")
            answer = "\n".join(summary_lines)
            structured = {
                "found": True,
                "mode": "keyword_offline",
                "intent": plan.intent,
                "entities_requested": plan.entities,
                "exact_terms": plan.exact_terms,
                "extracted_values": extracted_values,
                "matches": [
                    {
                        "document_id": ev.document_id,
                        "document_name": ev.source_file,
                        "page_number": ev.page_number,
                        "block_id": ev.block_id,
                        "source_method": ev.source_method,
                        "confidence": ev.confidence,
                        "score": ev.score,
                        "text": ev.text,
                    }
                    for ev in evidence_refs
                ],
                "documents_searched": documents_searched,
                "documents_pending": pending_details,
            }

        return {
            "plan": plan,
            "answer": answer,
            "structured_data": structured,
            "evidence": evidence_refs,
            "documents_searched": documents_searched,
            "documents_pending": documents_pending,
            "pending_details": pending_details,
            "mode": "keyword_offline",
            "warnings": warnings,
        }
