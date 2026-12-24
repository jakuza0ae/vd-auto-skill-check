#!/usr/bin/env python3
"""Inspect the live VD Vulkan layer telemetry produced by Sober/Roblox."""

import argparse
import json
import mmap
import os
import struct
import sys
import time
from pathlib import Path

SOBER_VULKAN_DIR = Path(".var/app/org.vinegarhq.Sober/data/vulkan")
SHM_MAGIC = 0x56444C59
HEADER_FORMAT = "=IIIIIIQQQfIIIIIII64sIIIIIII4xQQQQQQ80s"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)


def default_vulkan_dir() -> Path:
    """Resolve the active launcher profile while keeping Sober as fallback."""
    layer_dir = os.environ.get("VD_LAYER_DIR")
    if layer_dir:
        return Path(layer_dir).expanduser()
    quadra_dir = os.environ.get("VD_QUADRA_VULKAN_DIR")
    if quadra_dir:
        return Path(quadra_dir).expanduser()
    return _home_directory() / SOBER_VULKAN_DIR


def _decode_header(data: bytes):
    if len(data) < HEADER_SIZE:
        return None
    values = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
    (
        magic, version, struct_size, status_flags, pid, sequence,
        init_ts, last_ts, frame_count, current_fps,
        dropped_frames, sw_width, sw_height, sw_format, sw_mode, sw_img_count, sw_cur_idx,
        proc_name_raw,
        roi_x, roi_y, roi_width, roi_height, roi_stride, roi_offset, roi_size,
        roi_capture_count, roi_capture_ts,
        source_present_id,swapchain_generation,copy_completed_ns,published_ns,_padding,
    ) = values
    if magic != SHM_MAGIC:
        return None
    return {
        "magic": hex(magic),
        "version": version,
        "struct_size": struct_size,
        "status_flags": status_flags,
        "pid": pid,
        "sequence": sequence,
        "process_name": proc_name_raw.split(b"\x00")[0].decode("utf-8", errors="ignore"),
        "init_timestamp_ns": init_ts,
        "last_present_ns": last_ts,
        "frame_count": frame_count,
        "current_fps": round(current_fps, 2),
        "dropped_frames": dropped_frames,
        "swapchain": {
            "width": sw_width,
            "height": sw_height,
            "format": sw_format,
            "present_mode": sw_mode,
            "image_count": sw_img_count,
            "current_image_index": sw_cur_idx,
        },
        "source_present_id": source_present_id,
        "swapchain_generation": swapchain_generation,
        "copy_completed_ns": copy_completed_ns,
        "published_ns": published_ns,
        "roi": {
            "x": roi_x,
            "y": roi_y,
            "width": roi_width,
            "height": roi_height,
            "stride": roi_stride,
            "data_offset": roi_offset,
            "data_size": roi_size,
            "capture_count": roi_capture_count,
            "capture_timestamp_ns": roi_capture_ts,
        },
    }


def read_shm_header(shm_path: Path):
    try:
        with shm_path.open("rb", buffering=0) as f:
            for _ in range(3):
                f.seek(20)
                first = f.read(4)
                if len(first) < 4 or int.from_bytes(first, sys.byteorder) & 1:
                    continue
                f.seek(0)
                data = f.read(HEADER_SIZE)
                f.seek(20)
                if first == data[20:24] == f.read(4):
                    return _decode_header(data)
            return None
    except FileNotFoundError:
        return None
    except Exception as exc:
        return {"error": str(exc)}


def _home_directory() -> Path:
    if os.name == "posix" and not os.environ.get("HOME"):
        from pwd import getpwuid

        try:
            home = getpwuid(os.getuid()).pw_dir
        except KeyError as exc:
            raise RuntimeError("Cannot resolve the home directory") from exc
        if not home:
            raise RuntimeError("Cannot resolve the home directory")
        return Path(home)
    return Path.home()


def extension_installed() -> bool:
    xdg_data = os.environ.get("XDG_DATA_HOME")
    try:
        data_dir = Path(xdg_data) if xdg_data else _home_directory() / ".local/share"
    except RuntimeError:
        return False
    root = data_dir / "flatpak/extension/org.freedesktop.Platform.VulkanLayer.VDCapture"
    return any(root.glob("*/**/share/vulkan/implicit_layer.d/VkLayer_VD_capture.json")) if root.exists() else False


def print_status(vulkan_dir: Path):
    status_path = vulkan_dir / "vd_layer_status.json"
    shm_path = vulkan_dir / "vd_layer_shm.dat"
    log_path = vulkan_dir / "vd_layer.log"

    print("==================================================")
    print("       VD Vulkan Layer Diagnostic & Status        ")
    print("==================================================")
    print(f"Vulkan Directory : {vulkan_dir}")
    print(f"Extension Installed: {'YES' if extension_installed() else 'NO'}")

    if status_path.exists():
        try:
            status_json = json.loads(status_path.read_text())
            print("\n[Status JSON]")
            print(f"  PID            : {status_json.get('pid')} (Flatpak PID namespace)")
            print(f"  Process        : {status_json.get('process_name')}")
            print(f"  Frames Count   : {status_json.get('frames_presented')}")
            print(f"  Captures       : {status_json.get('captures', 0)}")
            print(f"  Current FPS    : {status_json.get('fps', 0):.1f}")
            sc = status_json.get("swapchain", {})
            print(f"  Resolution     : {sc.get('width')}x{sc.get('height')}")
            print(f"  Format / Mode  : Format={sc.get('format')} PresentMode={sc.get('present_mode')} Images={sc.get('image_count')}")
        except Exception as exc:
            print(f"\n[Status JSON Error]: {exc}")
    else:
        print("\n[Status JSON] Not generated yet")

    shm_data = read_shm_header(shm_path)
    if shm_data and "error" not in shm_data:
        print("\n[Live MMap Shared Memory Header]")
        print(f"  Magic / Version: {shm_data['magic']} / v{shm_data['version']} (Seq: {shm_data['sequence']})")
        print(f"  PID / Process  : {shm_data['pid']} ({shm_data['process_name']}) [PID is namespace-local]")
        print(f"  Status Flags   : {bin(shm_data['status_flags'])}")
        print(f"  Frame Counter  : {shm_data['frame_count']}")
        print(f"  Live FPS       : {shm_data['current_fps']}")
        print(f"  Dropped Capture: {shm_data['dropped_frames']}")
        sc = shm_data["swapchain"]
        print(f"  Swapchain      : {sc['width']}x{sc['height']} (Format {sc['format']}, ImgIdx {sc['current_image_index']})")
        roi = shm_data["roi"]
        print(f"  ROI            : {roi['width']}x{roi['height']} @ ({roi['x']},{roi['y']}) bytes={roi['data_size']} captures={roi['capture_count']}")
    elif shm_data and "error" in shm_data:
        print(f"\n[Live MMap Error]: {shm_data['error']}")

    if log_path.exists():
        print("\n[Recent Log Entries]")
        try:
            for line in log_path.read_text(errors="replace").splitlines()[-10:]:
                print("  " + line)
        except Exception as exc:
            print(f"  Error reading log: {exc}")
    print("==================================================")


def watch_status(vulkan_dir: Path, interval: float):
    shm_path = vulkan_dir / "vd_layer_shm.dat"
    print(f"Watching Vulkan layer live status (Interval {interval}s, Ctrl+C to stop)...")
    last_frames = 0
    last_time = time.time()
    try:
        while True:
            shm = read_shm_header(shm_path)
            now = time.time()
            if shm and "frame_count" in shm:
                frames = shm["frame_count"]
                fps = (frames - last_frames) / max(now - last_time, 1e-6)
                sc = shm["swapchain"]
                roi = shm["roi"]
                sys.stdout.write(
                    f"\r[PID {shm['pid']} {shm['process_name']}] Frames: {frames:<8} | FPS: {fps:5.1f} | "
                    f"Res: {sc['width']}x{sc['height']} | ImgIdx: {sc['current_image_index']} | "
                    f"Captures: {roi['capture_count']:<6} | ROI: {roi['width']}x{roi['height']}   "
                )
                sys.stdout.flush()
                last_frames = frames
                last_time = now
            else:
                sys.stdout.write("\rWaiting for active Vulkan layer process...   ")
                sys.stdout.flush()
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped.")


def main():
    parser = argparse.ArgumentParser(description="Inspect VD Vulkan layer status")
    parser.add_argument("--dir", type=Path)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    if args.dir is None:
        try:
            args.dir = default_vulkan_dir()
        except RuntimeError:
            parser.error("Cannot resolve the home directory. Specify the capture directory with --dir.")
    if args.watch:
        watch_status(args.dir, args.interval)
    else:
        print_status(args.dir)


if __name__ == "__main__":
    main()
