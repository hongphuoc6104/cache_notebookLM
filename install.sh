#!/usr/bin/env bash
set -euo pipefail

# Install or update cache_notebookLM globally as an Antigravity plugin + CLI + global rule.
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="${HOME}/.gemini/config/plugins/notebooklm"
BIN_DIR="${HOME}/.local/bin"
GEMINI_MD="${HOME}/.gemini/GEMINI.md"

if [ "${REPO_DIR}" != "${PLUGIN_DIR}" ]; then
  mkdir -p "$(dirname "${PLUGIN_DIR}")"
  if [ -d "${PLUGIN_DIR}/.git" ]; then
    git -C "${PLUGIN_DIR}" pull --ff-only
  else
    rm -rf "${PLUGIN_DIR}"
    git clone "${REPO_DIR}" "${PLUGIN_DIR}"
  fi
fi

cd "${PLUGIN_DIR}"

# Setup Python virtualenv
if [ ! -d ".venv" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv .venv --python python3
  else
    python3 -m venv .venv
  fi
fi

if command -v uv >/dev/null 2>&1; then
  uv pip install -p .venv/bin/python -r requirements.txt
else
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

chmod +x bin/nblm bin/nblm-cdp bin/nblm-memory scripts/bootstrap_project.sh hooks/memory_hooks.py
mkdir -p "${BIN_DIR}"
ln -sf "${PLUGIN_DIR}/bin/nblm" "${BIN_DIR}/nblm"
ln -sf "${PLUGIN_DIR}/bin/nblm-cdp" "${BIN_DIR}/nblm-cdp"
ln -sf "${PLUGIN_DIR}/bin/nblm-memory" "${BIN_DIR}/nblm-memory"

# Idempotently ensure Global Rule in ~/.gemini/GEMINI.md
mkdir -p "$(dirname "${GEMINI_MD}")"
touch "${GEMINI_MD}"
if ! grep -q "cache_notebookLM" "${GEMINI_MD}"; then
  cat >> "${GEMINI_MD}" <<'EOF'

3. **NotebookLM Universal Cache & Knowledge Hub (`cache_notebookLM`)**:
   - **Mọi dự án trên máy này** phải dùng `https://github.com/hongphuoc6104/cache_notebookLM.git`: kiểm tra `.notebooklm.json` + `.nblm/toolkit`; nếu chưa có thì chạy `nblm-memory bootstrap --project "<tên_dự_án>"` trước khi làm việc thực chất.
   - **Lưu trữ toàn diện & bảo mật**: chuyển mọi tri thức văn bản hóa được (tóm tắt chat/transcript, plan/artifacts, kiến trúc/code repo, `ISSUE/BUG/DECISION/EXP`, tài liệu `.docx/.pptx/.xlsx/.csv/.ipynb/PDF/URL/YouTube/Drive`) lên NotebookLM qua `nblm-memory` (tự động lọc bí mật; cấm đưa `.env`/cookie/`storage_state.json`).
   - **Tiết kiệm quota 4 tầng**: ưu tiên `.nblm/brief.md` (Tier 0) → `recall` local & `.nblm/guides/` (Tier 1) → `recall --remote` / `source search --json` (Tier 2) → `ask` / `verify` (Tier 3). Kiểm soát trần 50 nguồn bằng `nblm-memory quota` & `compact`.
   - **Chứng thực**: kiểm chứng số liệu/trích dẫn qua `nblm-memory verify "<claim>"`; quản lý auth headless qua `nblm-memory auth` và tắt Chrome bằng `nblm-cdp stop`.
EOF
fi

echo "[install.sh] Installed cache_notebookLM to ${PLUGIN_DIR} and linked CLIs in ${BIN_DIR}."
