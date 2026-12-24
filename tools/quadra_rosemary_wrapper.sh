#!/usr/bin/env bash
set -euo pipefail

# Quadra appends Rosemary's executable to this command when it uses a launch
# wrapper. Keep this script free of shell syntax in Quadra's settings and pass
# the final command through unchanged.
quadra_data_dir="${VD_QUADRA_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/quadra}"
vulkan_dir="${VD_QUADRA_VULKAN_DIR:-$quadra_data_dir/vulkan}"
manifest_dir="$vulkan_dir/implicit_layer.d"

mkdir -p "$vulkan_dir"
export VD_LAYER_DIR="$vulkan_dir"
export VD_CAPTURE_ENABLE="${VD_CAPTURE_ENABLE:-1}"
export VD_CAPTURE_INTERVAL_MS="${VD_CAPTURE_INTERVAL_MS:-0}"
export VD_BRIGHT_LOG="${VD_BRIGHT_LOG:-$quadra_data_dir/logs/roblox.log}"
if [[ "${VD_BRIGHT:-0}" != 0 ]]; then
  export VD_BRIGHT_ENABLE="${VD_BRIGHT_ENABLE:-1}"
else
  unset VD_BRIGHT_ENABLE
fi

# The Quadra-native install script places the implicit-layer manifest here.
# Preserve a caller-provided search path so this wrapper can coexist with other layers.
if [[ -n "${VK_IMPLICIT_LAYER_PATH:-}" ]]; then
  export VK_IMPLICIT_LAYER_PATH="$manifest_dir:$VK_IMPLICIT_LAYER_PATH"
else
  export VK_IMPLICIT_LAYER_PATH="$manifest_dir"
fi

if (($# == 0)); then
  printf '%s\n' 'Quadra Rosemary wrapper requires a command.' >&2
  exit 2
fi
exec "$@"
