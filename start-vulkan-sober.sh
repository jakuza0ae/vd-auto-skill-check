#!/usr/bin/env bash
set -euo pipefail

app_id="org.vinegarhq.Sober"
vulkan_dir="$HOME/.var/app/$app_id/data/vulkan"
log_file="/tmp/sober-vd-vulkan.log"

sober_is_running() {
  while read -r application pid child_pid; do
    [[ "$application" == "$app_id" ]] || continue
    if ps -o stat= -p "${pid},${child_pid:-$pid}" 2>/dev/null | grep -Eq '^[[:space:]]*[^Z[:space:]]'; then
      return 0
    fi
  done < <(flatpak ps --columns=application,pid,child-pid 2>/dev/null)
  return 1
}

# Flatpak briefly lists the installer's verification sandbox as it shuts down.
if sober_is_running && sleep .2 && sober_is_running; then
  printf '%s\n' 'Sober уже открыт. Не перезапускаю его.'
  printf '%s\n' 'Если он был запущен без Vulkan capture, закрой Sober вручную и снова запусти ./start-vulkan-sober.sh.'
  exit 0
fi

mkdir -p "$vulkan_dir"
rm -f "$vulkan_dir/vd_layer_shm.dat" "$vulkan_dir/vd_layer_status.json" "$vulkan_dir/vd_layer.log"

# Осветление в нашем слое: включается само, пока открыт Violence District (по логу Sober).
# VD_BRIGHT=0 выключает; сила настраивается на лету в $vulkan_dir/vd_bright.conf.
bright_args=()
if [[ "${VD_BRIGHT:-1}" != 0 ]]; then
  bright_args=(--env=VD_BRIGHT_ENABLE=1)
fi

flatpak run \
  --env=VD_CAPTURE_ENABLE=1 \
  --env=VD_CAPTURE_INTERVAL_MS=0 \
  "${bright_args[@]}" \
  "$app_id" \
  >"$log_file" 2>&1 &

printf '%s\n' 'Sober запущен с Vulkan capture и останется работать отдельно от solver.'
printf 'Лог: %s\n' "$log_file"
