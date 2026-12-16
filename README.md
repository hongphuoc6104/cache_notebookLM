# `cache_notebookLM` — Universal NotebookLM Project Cache, Knowledge Hub & Multi-Agent Bus

Bộ công cụ đa nền tảng (**Linux, macOS, Windows**) và đa tác nhân AI (**Antigravity, Claude Code, OpenAI Codex CLI / GPT, Gemini CLI**) biến **Google NotebookLM** thành bộ nhớ dài hạn, kho tri thức kiểm chứng nguồn (Closed-RAG) và bus giao tiếp dùng chung cho **mọi dự án** trên máy.

## Điểm mới nổi bật (v3.0)

- **Tự động khám phá đa tài khoản Google (`nblm-account`)**: Tự dò các profile `notebooklm-py` hiện có cùng toàn bộ profile trình duyệt **Chrome, Edge, Brave, Chromium** trên Linux, macOS và Windows. Khi có nhiều hơn 1 tài khoản (mã thoát `3` + `{"needs_selection": true}`), AI agent **bắt buộc hỏi người dùng** để chọn tài khoản rồi gắn riêng cho dự án (`.notebooklm.json`) hoặc đặt mặc định toàn máy (`~/.notebooklm/accounts.json`), tuyệt đối không tự đoán.
- **Bảo mật repo công khai**: Email thật chỉ lưu cục bộ trong `~/.notebooklm/accounts.json`; tệp `.notebooklm.json` của dự án chỉ giữ tên alias của profile.
- **Chạy đồng nhất trên Linux, macOS & Windows**: Bộ cài Python gốc `install.py` (kèm `install.sh` và `install.ps1`), launcher POSIX + shim `.cmd`/`.ps1` cho Windows, khóa tệp đa hệ điều hành (`fcntl` / `msvcrt`), cầu nối CDP tách biệt từng profile, và bộ script chạy sẵn trong `scripts/`.
- **Tương thích đa AI Agent (`install.py --agent auto`)**: Dùng chung một lõi CLI + `SKILL.md` + `rules/global_rule.md` cho **Antigravity**, **Claude Code**, **OpenAI Codex CLI (GPT)** và **Gemini CLI** thông qua lớp `adapters/`.

## Tính năng cốt lõi

1. **Quản lý Đa Tài khoản & Quota Thông minh (`nblm-account` / `nblm-memory account`)**
   - `nblm-account discover --json`: liệt kê mọi tài khoản Google sẵn có (không bao giờ in cookie/token).
   - `nblm-account add --from-browser <id> --name <profile>` / `nblm-account login <profile>`: nhập hoặc đăng nhập tài khoản mới.
   - `nblm-account use <profile> --project` hoặc `nblm-account default <profile>`: gắn tài khoản theo từng dự án hoặc toàn máy (ưu tiên: biến môi trường `NBLM_PROFILE` → `.notebooklm.json` → `~/.notebooklm/accounts.json` → `"default"`).
   - `nblm-memory quota`: hiển thị profile đang hoạt động, số nguồn hiện tại trên trần **300 nguồn/notebook** và hạn mức compute theo tài khoản (`nblm usage --categories`).

2. **Tiết kiệm Quota & Context Window 4 Tầng**
   - **Tier 0 (0 RPC)**: Hook `SessionStart` tự nạp `.nblm/brief.md` (~900 tokens) đầu mỗi phiên (hoặc agent đọc trực tiếp `.nblm/brief.md`).
   - **Tier 1 (0 RPC)**: Tìm kiếm trên `.nblm/archive/`, bản tóm tắt nguồn AI đã cache (`.nblm/guides/`), và bộ đệm câu hỏi/đáp án dùng chung (`.nblm/query_cache.json`, TTL 24h, tự xóa khi nguồn thay đổi).
   - **Tier 2 (0 LLM Chat Quota)**: Tìm đoạn văn bản đã đánh chỉ mục từ xa bằng `nblm-memory recall --scope docs --remote` (`nblm source search --json`).
   - **Tier 3 (Grounded Generation)**: `ask` và `verify` có giới hạn phạm vi `-s <source_id>` và tùy chọn `--save-as-note`.
   - **Gom gọn trước trần 300 nguồn**: `nblm-memory compact` (xem trước) → `nblm-memory compact --apply`.

3. **Everything-to-NotebookLM Ingestion (`save`, `ingest`, `log`, `sync-chat`, `sync-artifacts`, `snapshot-repo`)**
   - Tự động chuyển đổi sang Markdown sạch trước khi lưu: `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.tsv`, `.json`/`.jsonl` (tóm tắt schema + mẫu nếu >150KB), `.html`, `.ipynb`, và thư mục code (lọc theo `.gitignore`).
   - Nạp trực tiếp định dạng gốc NotebookLM hỗ trợ: `.pdf`, `.mp3/.wav/.m4a`, Web URLs (`--fallback-fetch`), YouTube transcripts, Google Drive (Docs/Slides/Sheets/PDF), và batch URLs (`--async-urls`).
   - Đồng bộ gia tăng hội thoại Antigravity hoặc Claude Code (`transcript.jsonl` / `~/.claude/projects/*/*.jsonl` → `sync-chat`), plan/artifacts (`sync-artifacts`), và snapshot kiến trúc repo (`snapshot-repo`).
   - **Bảo mật tự động**: Từ chối đọc `.env`, `storage_state.json`, `cdp_config.json`, `*.pem/*.key` và tự động redact token/API key/cookie trước khi ghi archive hoặc upload.

4. **Chứng thực & Xác minh (`verify` & `sync`)**
   - `nblm-memory verify "<claim>" --scope docs`: đối chiếu luận điểm/số liệu với tài liệu gốc, trả về verdict (`SUPPORTED | PARTIALLY_SUPPORTED | CONTRADICTED | UNFOUNDED`) kèm trích dẫn `[N]`, tên nguồn và nguyên văn.
   - Wrapper `nblm` tự động gọi `sync_auth(profile)` thử lại 1 lần khi phiên hết hạn; hỗ trợ cầu nối CDP headless riêng cho từng profile (`nblm-cdp`).

5. **Khai thác toàn bộ tính năng chính thức của Google NotebookLM**
   - **Collections & Personas**: `bootstrap` tự gom 2 notebook (`Memory` + `Docs`) vào Collection và cấu hình Persona chuyên biệt (`nblm configure`).
   - **Fast / Deep Research**: `nblm-memory research "<query>" --mode fast|deep --from web|drive --action discover|import-cited|import-all`.
   - **Studio Artifacts**: `nblm-memory studio <report|mind-map|audio|video|cinematic-video|slide-deck|infographic|flashcards|quiz|data-table>` (`mind-map --out dir` tự xuất kèm sơ đồ **Mermaid** `.md`; `data-table` xuất **Markdown + CSV**; `studio export` xuất sang Google Docs/Sheets).

6. **Multi-Agent ↔ NotebookLM Communication Bus**
   - Khóa tệp xuyên tiến trình đa hệ điều hành (`.nblm/.lock`), định danh agent (`--agent` / `AGY_AGENT_ROLE`), chia sẻ `query_cache.json` giữa mọi AI CLI trên cùng repo, và hàng đợi offline/rate-limit (`.nblm/outbox.jsonl` + `nblm-memory flush`).

## Cài đặt toàn máy (Linux, macOS & Windows)

### Linux / macOS
```bash
git clone https://github.com/hongphuoc6104/cache_notebookLM.git ~/.gemini/config/plugins/notebooklm
sh ~/.gemini/config/plugins/notebooklm/install.sh
```

### Windows (PowerShell 5.1+ / CMD)
```powershell
git clone https://github.com/hongphuoc6104/cache_notebookLM.git "$env:USERPROFILE\.gemini\config\plugins\notebooklm"
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.gemini\config\plugins\notebooklm\install.ps1"
```

### Tùy chọn cài đặt theo AI Agent (`install.py`)
```bash
# Tự nhận diện các AI agent đang có trên máy (Antigravity, Claude Code, Codex CLI, Gemini CLI):
python3 install.py --agent auto --account     # Windows: py -3 install.py --agent auto --account

# Hoặc chỉ định rõ: antigravity | claude | codex | gemini | all (kèm --dry-run / --uninstall / --json)
python3 install.py --agent all
```

## Thiết lập tài khoản & Khởi tạo cho dự án mới

1. **Khám phá & chọn tài khoản Google**:
   ```bash
   nblm-account discover
   nblm-account use <profile> --project   # hoặc: nblm-account default <profile>
   nblm-account status
   ```
   *(Nếu máy chưa có phiên đăng nhập nào: chạy `nblm-account login default` rồi `nblm-cdp stop`.)*

2. **Bootstrap cho dự án bất kỳ**:
   ```bash
   cd /path/to/your-project
   nblm-memory bootstrap --project "TenDuAn" --account <profile>
   ```
   Lệnh này gắn profile vào `.notebooklm.json`, cập nhật `.nblm/toolkit` & `.gitignore`, tạo/liên kết 2 notebook `Memory` + `Docs`, gán Collection + Persona, và dựng `.nblm/brief.md`.

3. **Script chạy sẵn đa nền tảng (`scripts/*.{py,sh,ps1,cmd}`)**:
   - `scripts/setup_account.{py,sh,ps1,cmd}` — khám phá, chọn hoặc đồng bộ tài khoản Google (tự trả mã `3` JSON khi chạy qua agent không có TTY).
   - `scripts/bootstrap_project.{py,sh,ps1,cmd}` — gắn tài khoản & khởi tạo dự án (`--cwd`, `--project`, `--account`).
   - `scripts/doctor.{py,sh,ps1,cmd}` (và `scripts/check_environment.py`) — kiểm tra sức khỏe `.venv`, `PATH`, trình duyệt, trạng thái auth đã che email và hooks (`--json`).
   - `scripts/update.{py,sh,ps1,cmd}` — cập nhật repo (`git pull --ff-only`) và chạy lại `install.py` an toàn.

## Cấu trúc thư mục

- `bin/nblm_memory.py` — CLI lõi quản lý cache dự án & multi-agent bus (`nblm-memory`)
- `bin/nblm_accounts.py` — Khám phá, ánh xạ và đồng bộ đa tài khoản trên mọi OS (`nblm-account`)
- `bin/nblm_wrap.py` — Wrapper Python đa nền tảng cho `notebooklm-py` theo profile (`nblm`)
- `bin/nblm_cdp.py` — Cầu nối trình duyệt CDP headless đa trình duyệt, tách riêng từng profile (`nblm-cdp`)
- `bin/nblm*` & `bin/*.cmd` — Launchers POSIX (`/bin/sh`) và Windows batch shims (bảo toàn `%ERRORLEVEL%`)
- `hooks/memory_hooks.py` & `hooks.json` — Lifecycle hooks chuẩn hóa (`SessionStart`, `PostToolUse`, `Stop`)
- `adapters/` & `.claude-plugin/` — Bộ tích hợp skill, rule và hook shims cho Claude Code, OpenAI Codex CLI và Gemini CLI
- `skills/notebooklm/SKILL.md` & `references/` — Skill trung lập agent cùng các playbook chi tiết
- `rules/AGENTS.md` & `rules/global_rule.md` — Quy tắc plugin và quy tắc toàn cục chèn có đánh dấu (`<!-- cache_notebookLM:begin/end -->`)
- `install.py`, `install.sh`, `install.ps1` & `scripts/` — Bộ cài đặt và script vận hành đa hệ điều hành
