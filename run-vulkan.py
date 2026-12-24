#!/usr/bin/env python3
"""Run the existing VD solver using pixels from the Vulkan capture layer."""

import argparse
from datetime import datetime
from functools import partial
import json
from pathlib import Path

import vd.runtime as runtime
from vd.vulkan_capture import MAX_UI_SCALE, MIN_UI_SCALE, VulkanCapture

from vd.planning import DEFAULT_RESPONSE_DELAY_SECONDS

VARIANTS = {
    "baseline": (60, 5),
    "responsive": (60, 0),
    "quiet": (60, 10),
}


def _print_interrupt_summary(directory):
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        print("\nStopped.", flush=True)
        return
    manifest = json.loads(manifest_path.read_text())
    if runtime.console_output_failed(manifest):
        return
    print("\nStopped.", flush=True)
    summary = dict(
        recording=str(directory),
        complete=manifest.get("complete"),
        frames_written=manifest.get("frames_written"),
        frames_dropped=manifest.get("frames_dropped"),
        recording_video_error=manifest.get("video_error"),
        capture_sequences_skipped=manifest.get("capture_sequences_skipped"),
        capture_source=manifest.get("capture_source"),
        capture_source_size=manifest.get("capture_source_size"),
        capture_frame_size=manifest.get("capture_frame_size"),
        capture_roi=manifest.get("capture_roi"),
        measurement_reasons=manifest.get("measurement_reasons"),
        detector_ui_scale=manifest.get("detector_ui_scale"),
        performance=manifest.get("performance"),
    )
    print(json.dumps(summary, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description="VD solver using Sober Vulkan shared-memory capture")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--variant", choices=VARIANTS, default="quiet")
    parser.add_argument("--lead-ms", "--response-delay-ms", type=float, default=DEFAULT_RESPONSE_DELAY_SECONDS*1000)
    parser.add_argument("--lead-uncertainty-ms", "--response-uncertainty-ms", type=float, default=20)
    parser.add_argument("--ui-scale", type=float, default=1.0,
                        help="physical size of the game's HUD relative to the default prompt and ring")
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--no-learn-lead", action="store_true")
    parser.add_argument("--video", action="store_true")
    parser.add_argument(
        "--observe", action="store_true",
        help="diagnostic mode: run Detector/Engine on every Vulkan frame without opening input devices",
    )
    args = parser.parse_args(argv)

    if args.seconds is not None and not 0 < args.seconds <= 86400:
        parser.error("seconds must be in (0, 86400]")
    if not 0 <= args.lead_ms <= 300 or not 0 <= args.lead_uncertainty_ms <= 100:
        parser.error("lead must be in [0, 300] ms; uncertainty in [0, 100] ms")
    if not MIN_UI_SCALE <= args.ui_scale <= MAX_UI_SCALE:
        parser.error(f"UI scale must be in [{MIN_UI_SCALE:g}, {MAX_UI_SCALE:g}]")

    fps, capture_priority = VARIANTS[args.variant]
    directory = args.recording or (
        Path(__file__).resolve().parent / "recordings" /
        datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    )

    capture_factory = partial(VulkanCapture, fps=fps, priority=capture_priority, ui_scale=args.ui_scale)

    if args.observe:
        print(
            "OBSERVE Vulkan: input отключён; Detector смотрит каждый swapchain-кадр; "
            f"profile={args.variant}; lead={args.lead_ms:g} ms; ui_scale={args.ui_scale:g}.",
            flush=True,
        )
    else:
        print(
            "RUN Vulkan: зайди в игру и удерживай LMB; Ctrl+C для остановки; "
            f"profile={args.variant}; capture=swapchain; lead={args.lead_ms:g} ms; ui_scale={args.ui_scale:g}.",
            flush=True,
        )

    try:
        result = runtime.run_session(
            seconds=args.seconds,
            synthetic=False,
            fps=fps,
            directory=directory,
            lead_seconds=args.lead_ms / 1000,
            lead_uncertainty=args.lead_uncertainty_ms / 1000,
            physical=not args.observe,
            learn_lead=False if args.observe else not args.no_learn_lead,
            recording=True,
            capture_priority=capture_priority,
            variant=args.variant,
            capture_source="vulkan",
            normalize_window_scale=False,
            video_recording=args.video,
            capture_factory=capture_factory,
        )
    except KeyboardInterrupt:
        _print_interrupt_summary(directory)
        return

    if not runtime.console_output_failed(result):
        print(json.dumps({k: v for k, v in result.items() if k not in ("rows", "events")}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)
    except (RuntimeError, ValueError, OSError) as exc:
        raise SystemExit("VD Vulkan: " + str(exc))
