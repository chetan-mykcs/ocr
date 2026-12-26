# Offline Document Intelligence System

A local-first, CPU-only, prompt-driven multi-document OCR & intelligence platform. Upload PDFs, scanned images, DOCX, XLSX, CSV, PPTX, TXT, or Markdown files, ask questions in natural language (English / Hinglish), and get structured answers (including valid JSON) with traceable page-level citations — **100% offline at runtime**.

> Designed and tested on **Intel Core i7-10610U (4C/8T), 16 GB RAM, CPU-only, no dedicated GPU, Windows 10/11**. Everything lives strictly inside this single project folder.

---

## Features

- **100% Offline at Runtime:** Zero cloud APIs, zero external CDNs, zero telemetry. All inference, OCR, indexing, and UI run locally on `127.0.0.1:8000`.
- **Parser-First Pipeline:** Uses native parsers for digital PDFs (`PyMuPDF`), DOCX, XLSX (preserving sheets, cell coordinates & formulas), CSV (encoding & delimiter detection), PPTX (slides, tables & notes), and TXT/MD. Runs CPU OCR only on scanned PDF pages and images.
- **Bundled Offline CPU OCR:** `rapidocr-onnxruntime` (ONNX Runtime CPU) with OpenCV preprocessing (deskew, CLAHE contrast, denoise, optional adaptive threshold). Pluggable adapters for PaddleOCR and Tesseract are also included.
- **Local Offline LLM (`llama-server.exe`):** Runs **`Qwen2.5-3B-Instruct-Q4_K_M.gguf`** (`2.10 GB`, Apache-2.0) as a persistent `127.0.0.1` CPU daemon with prompt caching and grammar-constrained JSON output (`response_format: {"type": "json_object"}`).
- **Evidence-First Retrieval:** SQLite + FTS5 keyword index with exact-match & spatial `bbox` key-value neighbor pairing (`Label | Value`), plus smart page selection for the LLM.
- **PDF Page Selection:** Filter queries to specific pages (e.g. `5`, `1,3`, `2-4`, or `All`) or click **Use page in query** from the Document Viewer.
- **Timing Visibility:** Shows exact document processing/OCR time (`processing_time_ms`) and end-to-end query latency (`query_time_ms`).
- **Multi-Format Exports:** Export query results as **JSON, CSV, XLSX, Markdown, or TXT**.
- **Security Defaults:** `localhost`-only binding, magic-byte file signature validation, path traversal protection, SHA-256 deduplication, `32,000`-char prompt limit, and prompt-injection boundary wrapping (`<document_content>`).

---

## Folder Structure

```text
ocr/
├── .venv/                  # Isolated Python 3.12 virtual environment (gitignored)
├── .cache/                 # Local pip / hf / paddle / tmp caches (gitignored)
├── config/
│   ├── app.yaml            # Host/port (127.0.0.1:8000), offline_runtime: true
│   ├── models.yaml         # LLM & OCR paths, n_ctx, threads, SHA-256, license
│   ├── processing.yaml     # OCR worker count (1), DPI, chunking limits
│   └── security.yaml       # Upload size, allowed formats, localhost CORS
├── models/
│   ├── llm/
│   │   ├── qwen2.5-3b-instruct-q4_k_m.gguf
│   │   ├── manifest.json
│   │   └── runtime/        # llama.cpp b13718 Windows x64 CPU (llama-server.exe)
│   ├── embeddings/         # Optional future local embeddings
│   ├── paddleocr/          # Optional local PaddleOCR weights
│   ├── tesseract/          # Optional local Tesseract data
│   └── layout/             # Optional layout models
├── backend/
│   ├── app/
│   │   ├── main.py         # FastAPI app, lifespan startup/shutdown, static UI
│   │   ├── api/v1/router.py
│   │   ├── core/           # Config loader & security helpers
│   │   ├── schemas/        # Pydantic v2 Unified Document Model
│   │   ├── database/       # SQLite schema (14 tables + FTS5) & repositories
│   │   └── services/       # file_manager, detection, parsers, ocr, router,
│   │                       # normalization, llm, retrieval, export, workers
│   └── tests/              # 42 automated unit, integration, OCR & offline tests
├── frontend/               # 100% offline web UI (no CDNs, no external fonts)
├── data/                   # originals/, rendered_pages/, extracted/, exports/, app.db
├── offline_packages/       # Downloaded zips/installers (llama.cpp zip, wheels)
├── scripts/
│   ├── setup_env.ps1       # Local environment setup script
│   └── verify_offline.py   # Verifies venv, dirs, configs, imports & zero cloud env
├── pyproject.toml
├── requirements.lock
└── PROJECT.md              # Full architecture specification
```

---

## How to Use

### 1. Start the Server

**Git Bash:**
```bash
cd "/d/New folder/ocr" && ./.venv/Scripts/python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

**PowerShell:**
```powershell
cd "d:\New folder\ocr"
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Open in your browser: **http://127.0.0.1:8000**

*(Note: `llama-server.exe` starts lazily on the first AI query and shuts down cleanly when you press `Ctrl+C`.)*

### 2. Workflow in the Web UI

1. **Workspace:** Select the default workspace or click **+ Workspace** to organize documents into separate collections.
2. **Upload Documents:** Drag and drop files or folders (PDF, PNG/JPG/TIFF/BMP, DOCX, XLSX/XLSM, CSV, PPTX, TXT, MD). Processing runs sequentially in the background (1 OCR worker) and displays status + total processing time (e.g. `18.4s` or `1m 12s`).
3. **Ask & Extract:**
   - Choose scope (**All workspace docs** or **Selected docs**).
   - Optionally filter **Pages** (e.g. `5`, `1,3`, or `2-4` — leave blank for automatic evidence-first page selection).
   - Enter any natural-language or JSON-schema prompt (up to `32,000` characters).
   - Example:
     ```text
     Extract GR number (GR Number/Builty Number) and vehicle number (Truck No) as JSON: {"gr_number": null, "vehicle_no": null}
     ```
   - View the result, mode badge (`local_llm_offline` or `keyword_offline`), **Pages** badge, **Time: X.Xs** badge, and traceable **Evidence & Citations** on the right.
4. **Document Viewer:** Inspect extracted pages, text blocks, tables, OCR confidence scores, and processing time. Click **Use page in query** on any page to jump straight back to **Ask & Extract** with that page pre-filled.
5. **Export:** Click **JSON**, **CSV**, **XLSX**, **MD**, or **TXT** in the Evidence & Citations panel to download the result.
6. **System Tab:** Check offline mode status, installed OCR engines, local LLM status (`qwen2.5-3b-instruct-q4_k_m.gguf`), and RAM info.

### 3. Verify & Run Tests

```bash
# Environment & offline config check
./.venv/Scripts/python.exe scripts/verify_offline.py

# Full test suite (42 tests: security, parsers, OCR, LLM, API, offline audit)
./.venv/Scripts/python.exe -m pytest backend/tests -v
```

### 4. Main API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/system/health` | Health check |
| `GET` | `/api/v1/system/capabilities` | OCR engines, LLM status, offline flag, RAM |
| `POST/GET` | `/api/v1/workspaces` | Create / list workspaces |
| `DELETE` | `/api/v1/workspaces/{id}` | Delete workspace |
| `POST/GET` | `/api/v1/workspaces/{id}/documents` | Upload / list documents |
| `GET` | `/api/v1/documents/{id}` | Document metadata & `processing_time_ms` |
| `GET` | `/api/v1/documents/{id}/status` | Processing status & `processing_time_ms` |
| `GET` | `/api/v1/documents/{id}/content` | Extracted pages, blocks & tables |
| `POST` | `/api/v1/documents/{id}/reprocess` | Reprocess a document |
| `POST` | `/api/v1/queries` | Run query (`workspace_id`, `prompt`, optional `document_ids`, `page_numbers`, `output_format`) |
| `GET` | `/api/v1/queries/{id}` | Saved query result, timings & `pages_searched` |
| `GET` | `/api/v1/queries/{id}/evidence` | Traceable citations |
| `POST/GET` | `/api/v1/exports` | Create / get export (`json`, `csv`, `xlsx`, `md`, `txt`) |
| `GET` | `/api/v1/exports/{id}/download` | Download export file |

---

## Fresh Setup on Another System

### Prerequisites
- Windows 10/11 (x64)
- **Python 3.12** installed and available on `PATH`
- **16 GB RAM** recommended (CPU-only; works without GPU)
- **~5 GB free disk space** inside the project folder
- One-time internet access during setup only (runtime is 100% offline)

### Option A — Fresh Online Setup (One-Time Download)

1. **Copy the project source** (excluding `.venv/`, `.cache/`, `data/*`, `models/llm/*.gguf`) to the target folder, e.g. `D:\ocr`.

2. **Create isolated venv & caches strictly inside the folder (PowerShell):**
   ```powershell
   cd "D:\ocr"
   mkdir .cache\pip, .cache\hf, .cache\paddle, .cache\tmp, models\llm\runtime, offline_packages\wheels, offline_packages\system_installers -Force
   $env:PIP_CACHE_DIR = "$PWD\.cache\pip"
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install -r requirements.lock
   ```

3. **Download required runtime & local LLM assets (one-time):**
   The included script downloads `llama.cpp` (`b13718` Windows x64 CPU) into `models/llm/runtime/` and `Qwen2.5-3B-Instruct-Q4_K_M.gguf` into `models/llm/`. If an asset is already downloaded and verified, it skips it automatically:
   ```powershell
   .\.venv\Scripts\python.exe scripts\download_assets.py
   ```
   *(Check status without downloading: `python scripts/download_assets.py --check-only`)*

4. **Verify the setup:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\verify_offline.py
   .\.venv\Scripts\python.exe -m pytest backend\tests -v
   ```

6. **Start the app:**
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
   ```

### Option B — Air-Gapped / Fully Offline Transfer

On a machine **with** internet, download all Python wheels once:
```powershell
cd "D:\ocr"
.\.venv\Scripts\python.exe -m pip download -r requirements.lock -d offline_packages\wheels
```

Copy these items to the offline machine inside the same folder:
- Project source (`backend/`, `frontend/`, `config/`, `scripts/`, `requirements.lock`, `pyproject.toml`)
- `offline_packages/wheels/`
- `models/llm/runtime/` (`llama-server.exe`, `llama-completion.exe`, DLLs)
- `models/llm/qwen2.5-3b-instruct-q4_k_m.gguf` and `models/llm/manifest.json`

Then on the **offline machine** (zero internet needed):
```powershell
cd "D:\ocr"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links=offline_packages\wheels -r requirements.lock
.\.venv\Scripts\python.exe scripts\verify_offline.py
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

---

## Troubleshooting & Notes

- **Why `llama-server.exe` instead of `llama-cpp-python`?** The prebuilt `llama-cpp-python` CPU wheel crashed on Intel 10th-gen i7-10610U with `STATUS_ILLEGAL_INSTRUCTION` (`0xc000001d`). Official `ggml-org/llama.cpp` Windows x64 CPU binaries run reliably with zero compilation.
- **CPU speed expectations:** On a 4C/8T laptop without a GPU, short questions and 5–15 field JSON extractions typically take **5–35 seconds** (first query includes cold `llama-server.exe` load). For very large 40–50 field nested JSON schemas, select the exact **Pages** number and split fields into smaller batches (e.g. header fields first, then line items) for best speed and accuracy.
- **PowerShell script policy:** If scripts like `setup_env.ps1` are blocked, run Python directly using `.\.venv\Scripts\python.exe` (or use Git Bash).
- **Port `8000` already in use:** Stop the old server with `Ctrl+C`, or pass `--port 8001` to uvicorn.
- **Keeping data & models out of Git:** `.gitignore` already excludes `.venv/`, `.cache/`, `data/*`, and model binaries. Never commit uploaded user documents.

---

## License & Models

- Local LLM: `Qwen2.5-3B-Instruct-Q4_K_M.gguf` — Apache-2.0 (`Qwen/Qwen2.5-3B-Instruct-GGUF`)
- Inference runtime: `ggml-org/llama.cpp` (`b13718` Windows x64 CPU) — MIT
- Default OCR: `rapidocr-onnxruntime` (`1.4.4`) + `onnxruntime` (`1.32.0`) — Apache-2.0 / MIT
