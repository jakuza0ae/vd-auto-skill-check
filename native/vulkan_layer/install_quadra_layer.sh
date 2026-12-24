#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd -- "$script_dir/../.." && pwd)"
quadra_data_dir="${VD_QUADRA_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/quadra}"
vulkan_dir="${VD_QUADRA_VULKAN_DIR:-$quadra_data_dir/vulkan}"
lib_dir="$vulkan_dir/lib"
manifest_dir="$vulkan_dir/implicit_layer.d"
wrapper_dir="$quadra_data_dir/vd"

"$script_dir/build_layer.sh"
mkdir -p "$lib_dir" "$manifest_dir"
mkdir -p "$wrapper_dir"
install -m 755 \
  "$root/build/vulkan-layer/libVkLayer_VD_capture.so" \
  "$lib_dir/libVkLayer_VD_capture.so"
sed "s|@LAYER_LIBRARY_PATH@|$lib_dir/libVkLayer_VD_capture.so|g" \
  "$script_dir/VkLayer_VD_capture.json.in" \
  > "$manifest_dir/VkLayer_VD_capture.json"
chmod 644 "$manifest_dir/VkLayer_VD_capture.json"
install -m 755 "$root/tools/quadra_rosemary_wrapper.sh" \
  "$wrapper_dir/quadra_rosemary_wrapper.sh"

printf '[INSTALL] Quadra Vulkan layer library: %s\n' "$lib_dir/libVkLayer_VD_capture.so"
printf '[INSTALL] Quadra Vulkan layer manifest: %s\n' "$manifest_dir/VkLayer_VD_capture.json"
printf '[INSTALL] Set Quadra Player launch wrapper to: %s\n' \
  "$wrapper_dir/quadra_rosemary_wrapper.sh"
