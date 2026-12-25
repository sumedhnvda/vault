#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
command -v bwrap >/dev/null || { echo "Install Bubblewrap and libseccomp first." >&2; exit 1; }
uv pip install --target .runtime -r runtime-requirements.txt
.venv/bin/python - <<'PY'
from demo import form_for, run

files = [{"path": "test.py", "text": "import numpy, cv2, sklearn, torch\nprint('Ready')"}]
assert run(files, form_for(files), {}, {}) == [{"text": "Ready"}]
print("Isolated CPU runtime ready.")
PY
