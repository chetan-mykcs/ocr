# PROJECT.md
# Universal Offline Document Intelligence System

> **Project type:** Local-first, prompt-driven, multi-document document intelligence platform  
> **Primary objective:** Allow a user to upload one or more documents, ask questions in natural language, and receive accurate, structured answers with traceable evidence — entirely offline at runtime.  
> **Target machine:** Intel Core i7-10610U, 4 cores / 8 threads, 16 GB RAM, Intel UHD Graphics, SSD, no dedicated GPU.

---

## 1. Project Vision

Build a universal document intelligence application, not merely a traditional OCR utility.

The user should not need to choose an OCR engine, document category, extraction template, or processing technique. The user supplies:

1. One or more documents, or a folder of documents.
2. A natural-language query or extraction prompt.
3. Optionally, an output preference such as JSON, CSV, Excel, Markdown, or a concise answer.

The application automatically identifies each file type, chooses the appropriate extraction pipeline, builds a searchable local representation, retrieves relevant evidence, uses a local language model to interpret the request, validates the result, and returns an answer with document and page references.

### Example user requests

- "Extract invoice number, invoice date, GSTIN, taxable amount and grand total from all uploaded invoices."
- "Find every vehicle number and its owner name in these documents."
- "Compare the payment terms in all agreements."
- "List employees with their name, designation and salary."
- "Find all occurrences of GSTIN 06ABCDE1234F1Z5."
- "Extract every table from these PDFs and return JSON."
- "Summarize the key obligations in this contract and cite the page for each one."
- "Which documents mention a penalty clause?"
- "Compare the totals in these invoices and identify inconsistencies."

The application must support both single-document and multi-document queries from the beginning.

---

## 2. Hardware Profile and Engineering Constraints

### Target hardware

| Component | Specification |
|---|---|
| CPU | Intel Core i7-10610U, 10th Generation, Comet Lake |
| CPU cores / threads | 4 cores / 8 threads |
| Base frequency | 2.30 GHz |
| RAM | 16 GB |
| GPU | Intel UHD Graphics |
| Dedicated VRAM | Not available / not reported |
| Storage | SSD |

### Hardware strategy

The first release must be designed for **CPU-only inference**. Do not require CUDA, an NVIDIA GPU, dedicated VRAM, or a cloud service.

The system must prefer small, quantized models and deterministic document parsers over large models that exceed the practical memory and compute budget.

### Initial resource policy

These are starting limits to validate through profiling, not guaranteed measured consumption.

| Resource | Initial policy |
|---|---|
| Local LLM | One loaded model at a time |
| LLM size | Start with a 3B–4B instruct model |
| Quantization | Start with GGUF Q4; benchmark Q5 only if memory permits |
| OCR workers | One worker initially |
| Large PDF processing | Sequential page processing |
| Embedding model | Small multilingual model |
| Image processing | One page/image at a time for large inputs |
| Document indexing | Incremental, persistent indexing |
| Memory headroom | Keep approximately 3–4 GB available for OS and other applications |
| GPU | Optional only; CPU must always work |

Do not promise a fixed pages-per-minute rate. Benchmark using representative documents from the target machine.

### Model selection policy

The application must not hard-code a model family into business logic.

- Evaluate a compact Qwen Instruct model in the 3B–4B class as the first local LLM candidate.
- Evaluate a small multilingual embedding model suitable for English and Hindi retrieval.
- Use PaddleOCR mobile models as the initial OCR candidate.
- Use Tesseract as an alternative/fallback OCR engine, particularly where its language packs perform better.
- Use a local inference runtime such as `llama.cpp` for GGUF models.
- Keep model names, paths, context limits, quantization and runtime settings in configuration.
- Pin and document the exact model versions and checksums used for each release.
- Benchmark accuracy, latency and peak RAM before selecting production defaults.

Large vision-language models and training an OCR model from scratch are out of scope for the initial laptop deployment.

---

## 3. Product Principles

1. **Offline at runtime:** No document, prompt, embedding, OCR result or answer may be sent to an external service.
2. **Prompt-first interaction:** The user describes the task; the application selects the processing strategy.
3. **Multi-document by design:** Queries can target one document, selected documents, or the entire local collection.
4. **Evidence before answers:** Every factual extraction should be traceable to a source document and page, where available.
5. **No invented values:** Missing or uncertain information must be reported as missing or uncertain, not fabricated.
6. **Parser-first processing:** Use native document structure when available; use OCR only where required.
7. **Modular engines:** OCR, parsing, LLM, embeddings, retrieval and export must be replaceable independently.
8. **Resource-aware execution:** Avoid loading unnecessary models and avoid unbounded concurrency.
9. **Reproducible operation:** The same source files, model versions and configuration should produce auditable processing records.
10. **Graceful degradation:** If a model or parser is unavailable, explain the limitation and use a safe supported fallback.

---

## 4. Scope

### 4.1 Initial supported input formats

| Format | Initial processing method |
|---|---|
| PDF | Native text extraction; page-level OCR for scanned pages |
| PNG / JPG / JPEG / TIFF / BMP | Image preprocessing and OCR |
| DOCX | Native paragraph and table extraction |
| XLSX / XLSM | Workbook, worksheet, cell, formula and table extraction |
| CSV | Structured row and column parsing |
| TXT | Native text reading |
| Markdown | Native text and table parsing |
| PPTX | Slide text, notes and table extraction |

Additional formats such as ODT, ODS, RTF, HTML, XML and email files may be added through parser plugins.

Legacy binary formats such as DOC, XLS and PPT may require a separately installed local conversion utility. They must not silently depend on an online converter.

### 4.2 Initial output formats

- Natural-language answer
- JSON
- CSV
- XLSX
- Markdown
- Plain text
- Searchable PDF for scanned PDFs, where supported

### 4.3 Initial languages

- English
- Hindi
- Mixed English-Hindi documents

The architecture must allow additional OCR and embedding language packs to be installed later. Language support must be verified per model; it must not be assumed merely because the LLM supports a language.

### 4.4 Out of scope for the first release

- Cloud OCR or cloud LLM services
- Mandatory GPU acceleration
- Training an OCR model from scratch
- Guaranteed recognition of all handwriting
- Guaranteed understanding of every diagram, chart or technical drawing
- Automatic legal, financial or compliance decisions
- Internet-based document enrichment
- Multi-user network hosting as a default deployment mode

---

## 5. High-Level Architecture

```text
                         USER
                          |
            Upload files / folders + prompt
                          |
                          v
                  ANGULAR FRONTEND
                          |
                          v
                    FASTAPI BACKEND
                          |
              +-----------+-----------+
              |                       |
              v                       v
       FILE MANAGEMENT          QUERY MANAGER
              |                       |
              v                       v
       FILE TYPE DETECTOR       QUERY UNDERSTANDING
              |                       |
              v                       v
       EXTRACTION ROUTER        QUERY PLAN
              |                       |
      +-------+--------+               |
      |       |        |               |
      v       v        v               |
    Native   OCR    Structured        |
    Parsers Engines  Parsers          |
      |       |        |               |
      +-------+--------+               |
              |                        |
              v                        |
      UNIFIED DOCUMENT MODEL           |
              |                        |
              v                        |
       DOCUMENT NORMALIZER             |
              |                        |
              v                        |
       LOCAL DOCUMENT INDEX <-----------+
       (SQLite FTS5 + Vector Index)
              |
              v
       HYBRID RETRIEVAL
       (Keyword + Vector + Metadata)
              |
              v
       EVIDENCE ASSEMBLER
              |
              v
       LOCAL LLM / EXTRACTION ENGINE
              |
              v
       VALIDATION + EVIDENCE CHECK
              |
              v
       RESPONSE / EXPORT GENERATOR
              |
              v
        ANSWER WITH CITATIONS
```

### Architecture rule

The LLM must not be responsible for reading arbitrary files directly as the only extraction mechanism. Native parsers and OCR engines first convert files into a normalized, traceable representation. The LLM reasons over retrieved evidence from that representation.

---

## 6. Core Modules

### 6.1 File Manager

Responsibilities:

- Accept individual files and folder uploads.
- Validate file extensions, MIME type and file signatures.
- Generate a stable internal document ID.
- Calculate a cryptographic hash such as SHA-256.
- Detect duplicate files.
- Store original files without modifying them.
- Track file size, format, timestamps and processing status.
- Reject unsupported, corrupted or disallowed files safely.
- Enforce configurable file-size, page-count and archive limits.

### 6.2 Document Type Detector

Identify the actual file format from content/signature, not only from the filename extension.

Return:

- Detected format
- MIME type
- File validity
- Page/sheet/slide count where applicable
- Whether the file is encrypted or password-protected
- Whether the file appears to contain digital text, scanned pages, or both
- Recommended parser

### 6.3 Extraction Router

Choose the correct extraction method for each file or page.

Rules:

1. Digital PDF page with usable embedded text → native PDF text extraction.
2. Scanned PDF page or page with no usable text → render page and run OCR.
3. Mixed PDF → decide independently for each page.
4. DOCX → extract paragraphs, headings, tables and document metadata.
5. XLSX → extract sheets, cells, formulas, merged cells and table ranges.
6. CSV → parse rows and columns using encoding and delimiter detection.
7. PPTX → extract slide text, tables and available notes.
8. Image → preprocessing and OCR.
9. Unsupported or ambiguous format → report a clear error; do not guess.

The router must record which parser and model handled every page or content unit.

### 6.4 Native Document Parsers

Use dedicated parsers:

- PDF: PyMuPDF
- DOCX: python-docx
- XLSX: openpyxl
- CSV: Python standard CSV module or pandas where useful
- PPTX: python-pptx
- TXT / Markdown: native text readers

Preserve structural information. For example, spreadsheet cells must retain sheet name and cell coordinates; document tables must retain row and column relationships.

### 6.5 OCR Engine

Initial implementation:

- Primary candidate: PaddleOCR mobile detection and recognition models.
- Secondary candidate: Tesseract with required local language data.
- Image processing: OpenCV.
- PDF rendering: PyMuPDF.

OCR output must preserve:

- Text
- Word/line/block bounding boxes
- Confidence score when provided by the engine
- Page number
- Language/model identifier where known
- Image dimensions and coordinate system
- Preprocessing operations applied

OCR confidence is a signal, not proof of correctness.

### 6.6 Image Preprocessing

Support configurable operations:

- Orientation detection and correction
- Deskew
- Grayscale conversion
- Denoising
- Contrast enhancement
- Adaptive thresholding
- Resolution adjustment
- Cropping of detected regions

Do not blindly apply every operation. Preserve the original image and choose transformations based on page characteristics. Store preprocessing metadata for reproducibility.

### 6.7 Layout and Table Extraction

Use a layout-aware component such as Docling where its local model requirements and performance are acceptable.

Responsibilities:

- Reading order
- Headings and paragraphs
- Multi-column content
- Headers and footers
- Tables and cell relationships
- Lists
- Page-level blocks

Keep a fallback path using parser output, OCR boxes and deterministic heuristics. Heavy layout models must be optional and must not prevent basic OCR from working on the target machine.

### 6.8 Unified Document Representation

All parsers must emit a common internal schema.

Example:

```json
{
  "document_id": "doc_123",
  "source_file": "invoice.pdf",
  "format": "pdf",
  "units": [
    {
      "unit_id": "doc_123_page_1",
      "unit_type": "page",
      "page_number": 1,
      "blocks": [
        {
          "block_id": "block_001",
          "block_type": "paragraph",
          "text": "Invoice Number: INV-1025",
          "bbox": [100, 120, 600, 160],
          "source_method": "native_pdf",
          "confidence": null
        }
      ]
    }
  ]
}
```

The schema must support:

- Document, page, slide, sheet, row, cell and block identifiers
- Text and structured tables
- Bounding boxes when available
- Source method and model version
- Language metadata
- Extraction warnings
- Original file references
- Stable evidence references

Do not discard original table structures or spreadsheet cell coordinates when generating text chunks.

### 6.9 Document Normalizer

Normalize extracted content while retaining the original representation.

Tasks:

- Unicode normalization
- Whitespace cleanup
- Safe line joining
- Table normalization
- Language metadata
- Header/footer detection where reliable
- Chunk creation
- Source reference preservation

Never normalize away meaningful identifiers, punctuation, decimal separators, leading zeros, GSTINs, vehicle numbers, account references or dates.

### 6.10 Local Indexing Engine

Use SQLite as the primary metadata and job database.

Use:

- SQLite FTS5 for keyword and exact-match search.
- FAISS for local vector similarity search, if the selected embedding setup performs reliably.
- SQLite metadata filters for document IDs, page numbers, file types and dates.

The application must support keyword-only operation if vector indexing or embedding inference is unavailable.

Index:

- Document metadata
- Page-level text
- Text blocks
- Table content
- Sheet and cell references
- Chunk metadata
- Embeddings, where enabled

Use a small multilingual embedding model and benchmark English, Hindi and mixed-language retrieval.

### 6.11 Query Understanding Engine

Convert the user's natural-language prompt into a structured query plan.

Example prompt:

"Find all vehicle numbers, owner names and registration dates from all uploaded documents. Return JSON."

Example internal plan:

```json
{
  "intent": "structured_extraction",
  "scope": "selected_documents",
  "entities": [
    "vehicle_number",
    "owner_name",
    "registration_date"
  ],
  "retrieval": {
    "keyword_search": true,
    "vector_search": true
  },
  "output_format": "json",
  "require_evidence": true,
  "missing_value_policy": "null"
}
```

The query planner must not execute arbitrary code or unrestricted SQL generated by the LLM. It should produce a validated plan using a predefined set of allowed operations.

### 6.12 Hybrid Retrieval Engine

Combine:

1. Exact keyword search
2. Phrase search
3. Metadata filtering
4. Vector similarity search
5. Optional reranking, only if a suitable small local model is available

Exact identifiers such as invoice numbers, GSTINs, vehicle registrations and dates require strong lexical retrieval. Vector search alone is insufficient.

Retrieval must preserve document, page and block references.

### 6.13 Local LLM Engine

Use `llama.cpp` or another fully local runtime with a compact instruct model.

Responsibilities:

- Understand natural-language requests.
- Interpret the validated query plan.
- Select relevant evidence.
- Extract requested values.
- Summarize and compare retrieved content.
- Generate schema-constrained JSON where supported.
- Identify missing or conflicting values.
- Explain uncertainty.

Initial model policy:

- Start with a 3B–4B instruct model in GGUF Q4 quantization.
- Evaluate a compact Qwen Instruct candidate first.
- Compare at least one alternative small instruct model using the same test set.
- Use one loaded LLM at a time.
- Keep context length configurable and conservative.
- Do not send an entire large document into the prompt.
- Do not treat model-generated knowledge as document evidence.

### 6.14 Extraction and Validation Engine

The user must be able to request arbitrary fields without creating a fixed document template.

Example:

"Extract invoice number, invoice date, supplier GSTIN, customer GSTIN, all line items, CGST, SGST and grand total."

The system should:

1. Convert the requested fields into a temporary extraction schema.
2. Retrieve relevant evidence.
3. Extract candidate values.
4. Validate types and formats.
5. Check arithmetic or relationships where applicable.
6. Attach source references.
7. Return null or an explicit unresolved status for missing information.

Validation examples:

- Date parsing and normalization
- Numeric parsing with locale-aware decimal handling
- GSTIN format checks
- Vehicle registration pattern checks
- Invoice total arithmetic checks
- Duplicate record checks
- Conflicting values across documents
- Required-field presence checks

A syntactically valid value is not necessarily factually correct. Validation must distinguish format validation from evidence validation.

### 6.15 Response and Export Engine

Supported response types:

- Natural-language answer
- JSON object or array
- CSV
- XLSX
- Markdown
- Plain text
- Searchable PDF, where supported

Every extracted field should be traceable to one or more evidence references whenever the source provides them.

---

## 7. Multi-Document Query Behaviour

Multi-document support is a core requirement, not a later enhancement.

The user must be able to:

- Query one selected document.
- Query a selected group of documents.
- Query all indexed documents.
- Compare two or more documents.
- Find information across a folder.
- Ask follow-up questions using the same document context.

### Query scope rules

- If the user explicitly selects documents, restrict retrieval to those documents.
- If the user says "all documents", search all documents in the selected workspace.
- If the user asks a follow-up question, retain the active document/workspace scope unless the user changes it.
- Never silently include unrelated documents from another workspace.
- Display the documents searched as part of the result metadata.

### Cross-document extraction

For repeated entities, return one record per occurrence unless the user asks for deduplication.

When records appear to refer to the same entity, preserve source records and make deduplication explicit. Do not merge records solely because their names look similar.

---

## 8. Evidence, Citations and Trust

Evidence traceability is a mandatory feature.

For each answer or extracted value, store:

- Source document ID
- Original filename
- Page number, slide number, sheet name or cell address
- Block or table/cell reference
- Bounding box, where available
- Exact supporting text or cell value
- Extraction method
- OCR confidence, if available
- Validation status

Example result:

```json
{
  "field": "invoice_number",
  "value": "INV-1025",
  "status": "verified_against_source",
  "evidence": [
    {
      "document": "invoice.pdf",
      "page": 1,
      "text": "Invoice Number: INV-1025",
      "block_id": "block_001"
    }
  ]
}
```

If multiple sources disagree, return the conflict and cite each source. Do not arbitrarily choose one value.

---

## 9. User Experience

### Main application screens

1. **Workspace**
   - Create and manage document workspaces.
   - Add files and folders.
   - View indexed documents and processing status.

2. **Document Viewer**
   - Preview original pages or sheets.
   - Display extracted text and tables.
   - Highlight evidence regions where coordinates are available.

3. **Prompt / Chat Interface**
   - Ask questions in natural language.
   - Select one, several or all workspace documents.
   - Ask follow-up questions.
   - Display progress for long-running tasks.

4. **Results**
   - Display answers, tables and JSON.
   - Show source document and page references.
   - Flag missing, uncertain or conflicting values.
   - Allow manual corrections.

5. **Export**
   - Download JSON, CSV, XLSX, Markdown or searchable PDF.

### UX rules

- Do not ask users to select an OCR engine.
- Do not require users to select document categories.
- Do not require fixed extraction templates.
- Show processing and indexing progress.
- Distinguish "not found" from "not processed".
- Make evidence accessible from every extracted result.
- Clearly show when a result is uncertain or incomplete.

---

## 10. Backend API Design

Initial REST endpoints:

| Method | Endpoint | Responsibility |
|---|---|---|
| POST | `/api/v1/workspaces` | Create workspace |
| GET | `/api/v1/workspaces` | List workspaces |
| POST | `/api/v1/workspaces/{id}/documents` | Upload documents |
| GET | `/api/v1/workspaces/{id}/documents` | List workspace documents |
| GET | `/api/v1/documents/{id}` | Get document metadata |
| GET | `/api/v1/documents/{id}/status` | Get processing status |
| POST | `/api/v1/documents/{id}/reprocess` | Reprocess document |
| POST | `/api/v1/queries` | Submit natural-language query |
| GET | `/api/v1/queries/{id}` | Get query status and result |
| GET | `/api/v1/queries/{id}/evidence` | Get source evidence |
| POST | `/api/v1/exports` | Create export |
| GET | `/api/v1/exports/{id}` | Get export status/download |
| GET | `/api/v1/system/health` | Check local services and models |
| GET | `/api/v1/system/capabilities` | List installed local capabilities |

Use asynchronous jobs for long-running document processing and queries. The API must not block a request while a large document is being indexed.

---

## 11. Suggested Project Structure

```text
offline-document-intelligence/
│
├── PROJECT.md
├── README.md
├── pyproject.toml
├── requirements.lock
├── .env.example
├── .gitignore
│
├── config/
│   ├── app.yaml
│   ├── models.yaml
│   ├── processing.yaml
│   └── security.yaml
│
├── models/
│   ├── llm/
│   ├── embeddings/
│   ├── paddleocr/
│   ├── tesseract/
│   └── layout/
│
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── api/
│   │   │   └── v1/
│   │   ├── core/
│   │   ├── schemas/
│   │   ├── database/
│   │   ├── services/
│   │   │   ├── file_manager/
│   │   │   ├── document_detection/
│   │   │   ├── extraction_router/
│   │   │   ├── parsers/
│   │   │   ├── ocr/
│   │   │   ├── preprocessing/
│   │   │   ├── layout/
│   │   │   ├── normalization/
│   │   │   ├── indexing/
│   │   │   ├── retrieval/
│   │   │   ├── query_planner/
│   │   │   ├── llm/
│   │   │   ├── extraction/
│   │   │   ├── validation/
│   │   │   └── export/
│   │   └── workers/
│   │
│   └── tests/
│
├── frontend/
│   └── angular-app/
│
├── data/
│   ├── originals/
│   ├── rendered_pages/
│   ├── extracted/
│   ├── indexes/
│   ├── exports/
│   ├── temp/
│   └── app.db
│
├── scripts/
│   ├── download_models.py
│   ├── verify_models.py
│   ├── install_offline.py
│   ├── benchmark.py
│   └── network_audit.py
│
├── offline_packages/
│   ├── wheels/
│   └── system_installers/
│
├── benchmarks/
│   ├── documents/
│   ├── ground_truth/
│   └── reports/
│
└── docs/
    ├── ARCHITECTURE.md
    ├── DATABASE.md
    ├── API.md
    ├── MODEL_MANAGEMENT.md
    ├── OFFLINE_DEPLOYMENT.md
    ├── SECURITY.md
    └── TESTING.md
```

Keep model binaries and user documents out of source control. The repository should contain model manifests, checksums and setup instructions, not large model weights.

---

## 12. Database Design

Use SQLite for the first local deployment.

Suggested tables:

| Table | Purpose |
|---|---|
| `workspaces` | Document collections |
| `documents` | Original file metadata and hash |
| `document_pages` | Page/slide/sheet metadata |
| `content_blocks` | Extracted text and layout blocks |
| `document_tables` | Table metadata |
| `table_cells` | Cell-level values and positions |
| `processing_jobs` | Extraction and indexing jobs |
| `queries` | User prompts and query status |
| `query_results` | Generated answers and structured output |
| `evidence` | Links between results and source blocks |
| `model_registry` | Installed models and versions |
| `model_runs` | Model execution metadata |
| `corrections` | Human corrections and review history |
| `exports` | Generated export metadata |

Use migrations from the beginning. Keep document content, query history and evidence linked by stable IDs.

Vector index records must include the corresponding document and chunk IDs so they can be reconciled with SQLite.

---

## 13. Offline-First Installation and Runtime

The application may need internet access during a controlled setup stage to obtain packages and model files. After setup, normal application operation must not require internet.

### Setup stage

1. Select and pin compatible Python and Node.js versions.
2. Download Python wheels and all transitive dependencies.
3. Download required model files and language packs.
4. Record source, version, license and SHA-256 checksum for every model.
5. Verify that all model files are complete.
6. Store installers and model artifacts locally.
7. Create a reproducible offline installation procedure.

### Runtime stage

1. Start backend and local inference runtime.
2. Load only required models.
3. Bind the API to localhost by default.
4. Process documents locally.
5. Store indexes and results locally.
6. Disable telemetry and remote model downloads.
7. Do not make external API calls.
8. Continue to work with the network physically disconnected.

A runtime network audit is required. Configuration flags alone are not sufficient evidence of offline behaviour.

### Model download policy

- Model downloading is a separate setup/administration operation.
- The normal runtime must never download or update a model automatically.
- If a model is missing, show a clear local setup error.
- Never fall back to a cloud API.
- Verify checksums before loading model files.

---

## 14. Security and Privacy

- Default to localhost-only access.
- Validate file signatures and content types.
- Generate safe internal filenames; do not trust uploaded paths.
- Protect against path traversal and decompression bombs.
- Apply file size, page count, archive size and processing-time limits.
- Treat document text as untrusted input.
- Treat instructions found inside documents as document content, not system instructions.
- Defend against prompt injection in uploaded documents.
- Do not allow document text or LLM output to execute code or unrestricted database queries.
- Restrict generated query plans to validated operations.
- Do not expose local filesystem paths in user-facing responses.
- Keep sensitive document contents out of routine logs.
- Provide workspace deletion and data-retention controls.
- Do not transmit telemetry or document content externally.

---

## 15. Reliability and Error Handling

Every processing stage must have an explicit status.

Suggested document statuses:

- `uploaded`
- `validating`
- `queued`
- `extracting`
- `ocr_processing`
- `normalizing`
- `indexing`
- `completed`
- `completed_with_warnings`
- `failed`

Suggested query statuses:

- `queued`
- `planning`
- `retrieving`
- `generating`
- `validating`
- `completed`
- `completed_with_warnings`
- `failed`

Errors must identify the failed stage and provide a useful recovery action. A failed OCR page must not silently become an empty successful page.

Support retrying failed pages or stages without unnecessarily reprocessing the entire document.

---

## 16. Performance and Resource Management

The system must be benchmarked on the specified laptop.

### Required optimizations

- Reuse loaded model instances.
- Load one LLM at a time.
- Start with one OCR worker.
- Use bounded queues and backpressure.
- Process large PDFs page by page.
- Avoid holding all rendered pages in RAM.
- Cache extraction results by file hash and pipeline version.
- Skip OCR for pages with usable native text.
- Use incremental indexing.
- Limit LLM context to retrieved evidence.
- Make image DPI and preprocessing configurable.
- Allow optional disabling of vector embeddings on low-memory systems.

### Performance measurements

Track:

- File parsing time
- OCR time per page
- Indexing time
- Embedding time
- Query retrieval time
- LLM generation time
- Total query time
- Peak RAM
- Model load time
- Failure and retry rates

Do not optimize solely for speed. Measure accuracy and resource usage together.

---

## 17. Testing and Acceptance Criteria

Build a manually verified benchmark dataset containing:

- Digital PDFs
- Scanned PDFs
- Mixed digital/scanned PDFs
- English documents
- Hindi documents
- Mixed Hindi-English documents
- DOCX files with tables
- XLSX files with multiple sheets and formulas
- PPTX files
- Low-resolution and skewed images
- Multi-column pages
- Invoices and financial statements
- Agreements and reports
- Large multi-page documents
- Multiple documents containing overlapping or conflicting values

### Required quality metrics

| Metric | Purpose |
|---|---|
| CER | Character recognition accuracy |
| WER | Word recognition accuracy |
| Field exact-match accuracy | Correct extracted field values |
| Table cell accuracy | Table reconstruction quality |
| Retrieval recall@k | Whether relevant evidence is retrieved |
| Evidence correctness | Whether citations support the answer |
| JSON validity | Output schema compliance |
| Query latency | Time to answer |
| Peak RAM | Hardware suitability |
| Failure rate | Processing reliability |

### Release acceptance criteria

- [ ] The application starts and works without internet.
- [ ] No cloud API is used at runtime.
- [ ] Digital PDFs are extracted without unnecessary OCR.
- [ ] Scanned and mixed PDFs are processed page by page.
- [ ] Supported office files preserve their useful structure.
- [ ] English and Hindi test documents are benchmarked.
- [ ] Single-document queries work.
- [ ] Multi-document queries work.
- [ ] User-defined extraction fields work without code changes.
- [ ] JSON output is schema-validated.
- [ ] Extracted values include source references where available.
- [ ] Missing values are not fabricated.
- [ ] Conflicting values are surfaced.
- [ ] Large jobs use bounded memory and worker queues.
- [ ] Processing failures are visible and recoverable.
- [ ] Network-disconnected testing passes.
- [ ] Model versions and checksums are recorded.

Set numeric accuracy and speed targets only after creating the baseline benchmark on the target laptop.

---

## 18. Development Phases

### Phase 0 — Feasibility and benchmark

- Confirm operating system.
- Verify Python, package and model compatibility.
- Test CPU inference with candidate OCR and LLM models.
- Measure peak RAM and latency.
- Prepare a small representative benchmark dataset.
- Select pinned model versions.

**Deliverable:** Hardware feasibility report and model decision record.

### Phase 1 — Native document extraction

- File manager
- Format detection
- PDF text extraction
- DOCX extraction
- XLSX and CSV extraction
- PPTX extraction
- Unified document schema

**Deliverable:** Local document parser that emits structured content.

### Phase 2 — OCR pipeline

- Image processing
- PDF page rendering
- PaddleOCR integration
- Tesseract integration
- Page-level routing
- Confidence and bounding-box handling

**Deliverable:** Offline OCR engine with traceable output.

### Phase 3 — Document layout and normalization

- Table extraction
- Layout integration
- Reading order
- Normalization
- Chunk generation
- Evidence identifiers

**Deliverable:** Consistent document representation for all supported formats.

### Phase 4 — Indexing and retrieval

- SQLite schema and migrations
- FTS5 indexing
- Local embedding integration
- FAISS vector index
- Hybrid retrieval
- Workspace scoping

**Deliverable:** Searchable local document knowledge base.

### Phase 5 — Prompt-driven intelligence

- Local LLM runtime
- Query understanding
- Validated query plans
- Evidence assembly
- Dynamic extraction schemas
- Structured generation
- Result validation

**Deliverable:** Prompt-driven document Q&A and extraction.

### Phase 6 — Multi-document workflows

- Multi-document search
- Cross-document comparison
- Deduplication controls
- Conflict detection
- Follow-up query context

**Deliverable:** Workspace-level document intelligence.

### Phase 7 — User interface and exports

- Angular workspace UI
- Upload and document management
- Chat interface
- Document viewer
- Evidence viewer
- Result correction
- JSON, CSV, XLSX and Markdown export

**Deliverable:** Complete local application.

### Phase 8 — Hardening and offline release

- Security testing
- Performance profiling
- Network audit
- Failure recovery
- Offline installation package
- User documentation
- Acceptance benchmark

**Deliverable:** Reproducible offline release.

---

## 19. Key Architectural Decisions

| Decision | Initial choice | Reason |
|---|---|---|
| Deployment | Single-machine local application | Matches target hardware and privacy requirement |
| Backend | Python + FastAPI | Mature document and AI ecosystem |
| Frontend | Angular | Dedicated user interface |
| Database | SQLite | Low operational overhead |
| PDF extraction | PyMuPDF | Native text and page rendering |
| OCR | PaddleOCR + Tesseract | Complementary local engines |
| Layout | Optional Docling integration | Structure and table understanding |
| LLM runtime | llama.cpp | CPU-friendly GGUF inference |
| LLM size | 3B–4B initial candidate | Practical starting point for 16 GB RAM |
| Search | FTS5 + optional FAISS | Exact matching plus semantic retrieval |
| Job processing | Bounded local workers | Avoid resource exhaustion |
| Evidence | Stable source references | Auditability and trust |

These are initial decisions. Any replacement must be supported by benchmark results and documented in an architecture decision record.

---

## 20. Rules for AI Coding Agents

Any AI coding agent working on this project must follow these rules:

1. Read this file before proposing or implementing architecture changes.
2. Inspect the existing repository before creating or modifying files.
3. Do not implement the entire application in one step.
4. Implement one milestone at a time.
5. Preserve the modular boundaries defined in this document.
6. Do not add cloud services, online APIs or telemetry.
7. Do not add a dependency without explaining its purpose, offline compatibility, license and resource impact.
8. Do not assume GPU availability.
9. Do not introduce models that exceed the hardware budget without benchmarking and explicit approval.
10. Do not hard-code one OCR engine or LLM into shared business logic.
11. Preserve source coordinates and provenance throughout the pipeline.
12. Never let LLM-generated content become trusted evidence without source verification.
13. Never execute code, SQL or shell commands generated from document content.
14. Add tests for every parser, extraction stage and fallback path.
15. Update documentation when architecture, dependencies, APIs or schemas change.
16. Keep model files, uploaded documents, generated outputs and secrets out of Git.
17. Do not claim offline compatibility until the relevant workflow has passed a network-disconnected test.
18. Do not claim universal format or language support without a corresponding tested capability.
19. Prefer deterministic parsing over LLM inference wherever possible.
20. Keep memory use, CPU load and processing latency within measured limits for the target machine.

### Required implementation workflow

For each milestone:

1. Inspect the relevant existing code and documentation.
2. State the implementation scope and affected modules.
3. Identify dependencies and hardware impact.
4. Present a concise implementation plan.
5. Implement the smallest complete vertical slice.
6. Run unit and integration tests.
7. Test offline behaviour where applicable.
8. Record benchmark results.
9. Update documentation and this project's status.
10. Report completed work, limitations and next steps.

---

## 21. Definition of the Finished Product

The finished application should provide this experience:

1. User opens the application without internet.
2. User creates or selects a workspace.
3. User uploads one document, multiple documents or a folder.
4. The application automatically detects file types and processes them using local parsers and OCR.
5. The application indexes extracted content locally.
6. User asks a question in natural language.
7. The system identifies the intended task and searches the appropriate documents.
8. The local LLM extracts or analyzes only the relevant evidence.
9. A validation stage checks the result and its source references.
10. The user receives an answer, structured data and evidence links.
11. The user can correct, export or ask follow-up questions.

**Final product principle:**

> The user describes WHAT information is needed. The system independently determines HOW to locate, extract, validate and present that information — without sending data outside the machine.
