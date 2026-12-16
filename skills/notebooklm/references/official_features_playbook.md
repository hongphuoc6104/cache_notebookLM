# Official Google NotebookLM Features — Full Exploitation Playbook

Distilled from Google NotebookLM official architecture & capabilities so agents exploit **100% of NotebookLM's features** while staying inside quota and source limits.

## 1. Closed-RAG & Grounded Citations (Why NotebookLM Beats Generic Context)
- **Zero-Hallucination Grounding**: NotebookLM answers strictly from sources uploaded to that notebook and attaches clickable `[1]`, `[2]` citations pointing to exact passages.
- **Keep `memory` and `docs` Separated**:
  - `docs` holds primary evidence (papers, PDFs, specs, web docs, Drive docs, YouTube talks, audio recordings). Never pollute `docs` with chat drafts so `verify` citations remain authoritative.
  - `memory` holds evolving project state (`CHAT`, `PLAN`, `ISSUE`, `BUG`, `DECISION`, `EXP`, `DOC`, `CODE`, `NOTE`, `INDEX`).

## 2. Source Limits & Engineering Patterns (300 Sources / 500k Words Each)
- NotebookLM Plus / Pro tier allows **300 sources per notebook** (50 on Free tier), up to **500,000 words per source**.
- **Maximize capacity**:
  - Bundle related small files/code directories into one structured `[CODE]` or `[DOC]` source rather than uploading 30 tiny files as separate sources.
  - Use log rotation (`nblm-memory save`) for `[CHAT]`, `[PLAN]`, `[EXP]` so months of work stay in 1–2 sources until 350k chars.
  - Monitor slots with `nblm-memory quota`; consolidate closed items with `nblm-memory compact --apply`.
  - Keep URL and Google Drive sources fresh using `nblm-memory refresh-sources --clean`.

## 3. Multi-Format Ingestion Matrix
| Input Type | Command | Notes |
| --- | --- | --- |
| PDF / EPUB / Audio (`.mp3`, `.wav`, `.m4a`) | `nblm-memory ingest file.pdf --scope docs` | Native upload; NotebookLM transcribes audio & indexes PDFs |
| Office (`.docx`, `.pptx`, `.xlsx`, `.odt`) | `nblm-memory ingest deck.pptx` | Auto-extracted to clean Markdown headings/slides/tables |
| Datasets (`.csv`, `.tsv`, `.json`, `.jsonl`) | `nblm-memory ingest data.csv` | Markdown table (<=300 rows) or schema+sample digest (>150KB) |
| Web Page / Docs URL | `nblm-memory ingest https://... --scope docs` | Uses `--fallback-fetch` automatically if dynamic JS blocks crawl |
| Batch URLs | `nblm-memory ingest url1 --async-urls url2 url3` | Non-blocking `AddSourcesAsync` queue |
| YouTube Video | `nblm-memory ingest https://youtu.be/...` | Automatically ingests transcript |
| Google Drive Docs / Slides / Sheets | `nblm-memory ingest https://docs.google.com/...` | Links natively via `add-drive` (refreshable via `refresh-sources`) |
| Jupyter Notebook (`.ipynb`) | `nblm-memory ingest exp.ipynb --kind EXP` | Extracts Markdown, code, and text/error outputs (strips base64 images) |

## 4. Chat Personas, Source Filtering & Interactive Notes
- **Custom Personas (`nblm configure`)**: Set during `bootstrap` (`Senior Architect & Historian` for `memory`; `Strict Technical Verifier` for `docs`). Adjust anytime with `nblm configure -n <id> --mode concise|detailed|learning-guide` or `--persona "..."`.
- **Source Scoping (`-s <sid>`)**: When verifying a specific paper or module, always pass `-s <sid>` to `ask` / `verify` / `source search` to avoid cross-noise and increase precision.
- **Interactive Citation Notes (`--save-as-note`)**: Save critical synthesized findings directly inside the NotebookLM UI with interactive `[N]` hover-anchor citations intact.

## 5. Fast & Deep Research (Web & Google Drive)
- **Fast Discovery (non-mutating)**: `nblm-memory research "<topic>" --action discover` returns candidate web sources without bloating the 300-source cap.
- **Deep Research + Cited Import**: `nblm-memory research "<topic>" --mode deep --from web --action import-cited --scope docs` runs deep synthesis and imports **only cited** high-signal sources into `docs`.
- Use `--from drive` to discover relevant documents across the user's Google Drive.

## 6. Studio Panel — Full Artifact Automation
- **Briefing Doc / Study Guide / Blog / Custom Report**:
  `nblm-memory studio report --format briefing-doc|study-guide|blog-post --prompt "Focus on ..." --wait`
- **Mind Map → Mermaid Diagram**:
  `nblm-memory studio mind-map --kind interactive --out ./docs/diagrams --title "Architecture"`
  Downloads JSON and generates a renderable Mermaid `mindmap` `.md` file automatically.
- **Audio Overview (AI Podcast)**:
  `nblm-memory studio audio --format deep-dive|brief|critique|debate --length short|default|long --language vi --prompt "..."`
- **Video / Cinematic Video / Slide Deck / Infographic**:
  `nblm-memory studio slide-deck --prompt "..." --wait` → `nblm-memory studio download slide-deck --out ./slides`
- **Quiz & Flashcards** (onboarding new engineers/researchers):
  `nblm-memory studio quiz --prompt "Test key architecture invariants"`
- **Data Tables (CSV + Markdown)**:
  `nblm-memory studio data-table --prompt "Compare baseline models, WER, CER, latency"` (uses grounded `ask` extraction since Studio removed legacy `data-table` creation).
- **Export to Google Docs / Sheets**:
  `nblm-memory studio export <artifact_id> --title "Report Draft" --export-type docs`

## 7. Account Organization & Sharing
- **Collections**: `bootstrap` groups project notebooks into an Account Collection (default `"Antigravity Projects"`) via `nblm collection`.
- **Labels**: `nblm-memory` tags every source with kind emoji (`🐞 BUG`, `🧪 EXP`, `📚 REF`) and lifecycle status (`status: open`, `status: resolved`, etc.).
- **Sharing**: `nblm share add <collaborator-email> --permission viewer` or `nblm share view-level chat-only` for safe external Q&A or multi-profile access.
