#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_id="org.vinegarhq.Sober"
vulkan_dir="$HOME/.var/app/$app_id/data/vulkan"
shm_path="$vulkan_dir/vd_layer_shm.dat"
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
        message = "Общий буфер Vulkan ещё не создан или недоступен."
    elif header["version"] != 3 or header["struct_size"] != HEADER_SIZE:
        message = f"Несовместимый буфер Vulkan: v{header['version']}, размер заголовка {header['struct_size']}."
    elif not header["status_flags"] & active:
        message = "Прежний Vulkan-процесс завершил захват. Новый ещё не опубликовал кадры."
    elif header["status_flags"] & capture_ready != capture_ready:
        message = "Vulkan работает, но захват текущего окна ещё недоступен."
    elif header["frame_count"] > 0 and 0 <= time.monotonic_ns() - header["last_present_ns"] <= 2_000_000_000:
        raise SystemExit(0)
    else:
        message = "Vulkan layer v3 доступен, но новых кадров пока нет."
    if time.monotonic() >= deadline:
        print(message, file=sys.stderr)
        raise SystemExit(1)
    time.sleep(.1)
PY
then
  printf '%s\n' 'Проверь, что Sober открыт через ./start-vulkan-sober.sh и окно игры рисует кадры.' >&2
  exit 2
fi

printf '%s\n' 'Подключаю solver к уже открытому Sober. Ctrl+C остановит только solver.'
exec "$python_bin" "$project_dir/run-vulkan.py" "$@"
