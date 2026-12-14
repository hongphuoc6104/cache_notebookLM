# `cache_notebookLM` — Universal NotebookLM Project Cache, Knowledge Hub & Multi-Agent Bus

Bộ plugin + skill + CLI + hooks + global rules biến **Google NotebookLM** thành bộ nhớ dài hạn, kho tri thức kiểm chứng nguồn (Closed-RAG) và bus giao tiếp giữa các AI agents cho **mọi dự án** trên máy.

## Tính năng cốt lõi

1. **Everything-to-NotebookLM Ingestion (`save`, `ingest`, `log`, `sync-chat`, `sync-artifacts`, `snapshot-repo`)**
   - Tự động chuyển đổi sang Markdown sạch trước khi lưu: `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.tsv`, `.json`/`.jsonl` (tóm tắt schema + mẫu nếu >150KB), `.html`, `.ipynb`, và thư mục code (lọc theo `.gitignore`).
   - Nạp trực tiếp định dạng gốc NotebookLM hỗ trợ: `.pdf`, `.mp3/.wav/.m4a`, Web URLs (`--fallback-fetch`), YouTube transcripts, Google Drive (Docs/Slides/Sheets/PDF), và batch URLs (`--async-urls`).
   - Đồng bộ gia tăng hội thoại (`transcript.jsonl` → `sync-chat`), plan/artifacts (`sync-artifacts`), và snapshot kiến trúc repo (`snapshot-repo`).
   - **Bảo mật tự động**: Từ chối đọc `.env`, `storage_state.json`, `cdp_config.json`, `*.pem/*.key` và tự động redact token/API key/cookie trước khi ghi archive hoặc upload.

2. **Tiết kiệm Quota & Context Window 4 Tầng**
   - **Tier 0 (0 RPC)**: Hook `SessionStart` tự nạp `.nblm/brief.md` (~900 tokens) đầu mỗi phiên.
   - **Tier 1 (0 RPC)**: Tìm kiếm trên `.nblm/archive/`, bản tóm tắt nguồn AI đã cache (`.nblm/guides/`), và bộ đệm câu hỏi/đáp án dùng chung (`.nblm/query_cache.json`, TTL 24h, tự xóa khi nguồn thay đổi).
   - **Tier 2 (0 LLM Chat Quota)**: Tìm đoạn văn bản được đánh chỉ mục bằng `nblm-memory recall --scope docs --remote` (`nblm source search --json`).
   - **Tier 3 (Grounded Generation)**: `ask` và `verify` có giới hạn phạm vi `-s <source_id>` và tùy chọn `--save-as-note`.
   - **Quản lý trần 50 nguồn/notebook**: `nblm-memory quota` (kèm quota compute tài khoản `nblm usage --categories`) và `nblm-memory compact --apply`.

3. **Chứng thực & Xác minh (`verify` & `auth`)**
   - `nblm-memory verify "<claim>" --scope docs`: đối chiếu luận điểm/số liệu với tài liệu gốc, trả về verdict (`SUPPORTED | PARTIALLY_SUPPORTED | CONTRADICTED | UNFOUNDED`) kèm trích dẫn `[N]`, tên nguồn và nguyên văn.
   - `nblm-memory auth check|sync|login|profiles|doctor`: xác thực qua headless Chrome CDP (`nblm-cdp`), tự động dò Chrome profile đăng nhập trên máy mới.

4. **Khai thác toàn bộ tính năng chính thức của Google NotebookLM**
   - **Collections & Personas**: `bootstrap` tự gom 2 notebook (`Memory` + `Docs`) vào Collection `"Antigravity Projects"` và cấu hình Persona chuyên biệt (`nblm configure`).
   - **Fast / Deep Research**: `nblm-memory research "<query>" --mode fast|deep --from web|drive --action discover|import-cited|import-all`.
   - **Studio Artifacts**: `nblm-memory studio <report|mind-map|audio|video|cinematic-video|slide-deck|infographic|flashcards|quiz|data-table>`
     - `mind-map --out dir` tự tải JSON và xuất kèm sơ đồ **Mermaid** `.md`.
     - `data-table` tự xuất bảng **Markdown + CSV** chuẩn hóa từ `ask`.
     - Hỗ trợ `studio export` sang Google Docs/Sheets và `refresh-sources` cho nguồn Web/Drive cũ.

5. **Multi-Agent ↔ NotebookLM Communication Bus**
   - Khóa tệp xuyên tiến trình (`fcntl.flock` trên `.nblm/.lock`), định danh agent (`--agent` / `$AGY_AGENT_ROLE`), chia sẻ `query_cache.json`, và hàng đợi offline/rate-limit (`.nblm/outbox.jsonl` + `nblm-memory flush`).

## Cài đặt toàn máy (1 lệnh)

```bash
git clone https://github.com/hongphuoc6104/cache_notebookLM.git ~/.gemini/config/plugins/notebooklm
bash ~/.gemini/config/plugins/notebooklm/install.sh
```

Nếu chưa đăng nhập Google trên Chrome CDP:
```bash
nblm-memory auth login   # Đăng nhập trong cửa sổ Chrome mở ra
nblm-memory auth sync && nblm-cdp stop
```

## Khởi tạo cho mọi dự án mới (1 lệnh)

```bash
cd /path/to/your-project
nblm-memory bootstrap --project "TenDuAn"
```

Lệnh này tự động clone/cập nhật `cache_notebookLM` vào `.nblm/toolkit`, cập nhật `.gitignore`, tạo/liên kết 2 notebook `Memory` + `Docs`, gán Collection + Persona, và dựng `.nblm/brief.md`.

## Cấu trúc thư mục

- `bin/nblm_memory.py` — CLI lõi (`nblm-memory` v3)
- `bin/nblm_cdp.py` — Cầu nối Chrome CDP headless & sync cookie (`nblm-cdp`)
- `bin/nblm` — Wrapper `notebooklm-py` tự động re-sync auth khi hết hạn
- `hooks/memory_hooks.py` & `hooks.json` — Lifecycle hooks (`SessionStart`, `PostToolUse`, `Stop`)
- `skills/notebooklm/SKILL.md` & `references/` — Skill + playbook CLI, tính năng chính thức và multi-agent bus
- `rules/AGENTS.md` — Quy tắc gọn nhẹ luôn nạp khi plugin bật
- `install.sh` & `scripts/bootstrap_project.sh` — Cài đặt toàn máy & khởi tạo dự án
