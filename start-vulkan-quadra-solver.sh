#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
quadra_data_dir="${VD_QUADRA_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/quadra}"
vulkan_dir="${VD_QUADRA_VULKAN_DIR:-$quadra_data_dir/vulkan}"
export VD_LAYER_DIR="${VD_LAYER_DIR:-$vulkan_dir}"
shm_path="$VD_LAYER_DIR/vd_layer_shm.dat"
python_bin="$project_dir/.venv/bin/python"
if [[ ! -x "$python_bin" ]]; then
  python_bin="$(command -v python3)"
fi

if ! "$python_bin" - "$project_dir" "$shm_path" <<'PY'
import sys
import time
from pathlib import Path

project_dir = Path(sys.argv[1])
shm_path = Path(sys.argv[2])
sys.path.insert(0, str(project_dir))
from tools.vulkan_layer_status import HEADER_SIZE, read_shm_header

active = 1 << 0
capture_ready = (1 << 1) | (1 << 2)
deadline = time.monotonic() + 3.5
while True:
    header = read_shm_header(shm_path)
    if not header or "error" in header:
        message = "Quadra Vulkan shared memory is not available yet."
    elif header["version"] != 3 or header["struct_size"] != HEADER_SIZE:
        message = f"Incompatible VD Vulkan buffer: v{header['version']}, size {header['struct_size']}."
    elif not header["status_flags"] & active:
        message = "The Quadra Vulkan layer is not active."
    elif header["status_flags"] & capture_ready != capture_ready:
        message = "Quadra Vulkan is running, but no swapchain capture is ready."
    elif header["frame_count"] > 0 and 0 <= time.monotonic_ns() - header["last_present_ns"] <= 2_000_000_000:
        raise SystemExit(0)
    else:
        message = "Quadra Vulkan layer is active, but no recent frame is available."
    if time.monotonic() >= deadline:
        print(message, file=sys.stderr)
        raise SystemExit(1)
    time.sleep(.1)
PY
then
  printf '%s\n' 'Проверь, что Quadra запущен с Metal (via Vulkan) и launch wrapper vd/tools/quadra_rosemary_wrapper.sh.' >&2
  exit 2
fi

printf '%s\n' 'Подключаю solver к Quadra/Rosemary Vulkan layer. Ctrl+C остановит только solver.'
exec "$python_bin" "$project_dir/run-vulkan.py" "$@"
