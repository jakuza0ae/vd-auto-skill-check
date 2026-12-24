# Project map

Scope verified 2026-10-19 from README, entry points and the timing/capture modules;
prompt matching rechecked 2026-10-24 against the user's updated-game screenshot.
This repository is an external CV skill-check solver plus a browser practice app.
It contains no Roblox place tree, Luau scripts, RemoteEvents, RemoteFunctions,
ModuleScripts or game datastore implementation. Those game internals are unknown.
Rojo exists on this machine but has no project configuration/sourcemap here.
Roblox Studio MCP tools are exposed; their connection and project ownership are
unverified and are not needed to inspect this solver. Nothing was installed.

## Entry points and hot path

- `start-vulkan-sober.sh`: manually launch Sober with the installed capture
  layer. `start-vulkan-solver.sh` validates the already running layer and starts
  `run-vulkan.py`; it never automatically restarts Sober.
- `native/vulkan_layer/install_quadra_layer.sh` installs a native/AppImage
  Quadra manifest and DSO. `tools/quadra_rosemary_wrapper.sh` is intended for
  Quadra's Player launch wrapper and exports the shared `VD_LAYER_DIR`, capture,
  brightness and Quadra log settings. The installer copies that wrapper into
  Quadra's own data directory so a Flatpak launch can reach it.
  `start-vulkan-quadra-solver.sh` validates the Quadra SHM and starts the same solver.
  Quadra Flatpak runtime compatibility is not verified here.
- `run-vulkan.py` / `run.py` -> `vd/runtime.py`: CLI configuration and the
  single-owner capture, CV, lifecycle and dispatch loop. Portal capture is an
  alternative exposed by `start-solver.sh`.
- On Windows `run.py` starts `vd/windows_capture.py` -> `native/windows_capture.cpp`.
  DXGI duplicates the chosen monitor, copies only the scaled center ROI and
  publishes it over a pipe with separate desktop present, acquisition and copy
  timestamps from QPC, plus the count of accumulated DXGI frames. The default is the primary monitor with a 60 FPS capture limit.
  `vd/windows_input.py` uses Win32 mouse state and Space output. Dispatch also
  verifies that the foreground Roblox window contains the captured region and
  that focus and the button still match just before keydown.
- `native/vulkan_layer/vd_capture_layer.cpp/.h` -> `vd/vulkan_capture.py`:
  three asynchronous GPU staging slots, a worker publishing the latest completed
  ROI, and SHM v3. Native telemetry reports the running layer build's digest. Source
  time, GPU-copy completion, publication, epoch and swapchain generation stay
  separate. Consumer lease: 250 ms heartbeat, 2 s expiry. Pixel seqlock protects
  reads; a busy writer never authorizes input from unchecked source metadata.
  A retired swapchain stops publishing pixels while its resources follow the
  original Vulkan teardown lifetime.
  An explicit nondefault Vulkan HUD scale uses all 256×256 native pixels
  with a matching detector offset; default mode keeps the 320×240 canvas.
  The reader can defer conversion within 1 ms of an existing prediction's
  press time while its limits still allow the press and the source matches.
  The layer releases exclusive SHM ownership at last-instance teardown and a
  waiting capture worker can claim it after the old writer releases it.
  Optional display-only brightness pass (`VD_BRIGHT_ENABLE`, `vd_bright.conf`,
  `VD_BRIGHT_LOG` or Sober-log fallback) runs after the capture copy in the same
  present hook. Capture always receives the original pixels.
- `vd/vision.py` -> `vd/motion.py` -> `vd/planning.py`: independent image
  measurements, robust speed/latest accepted phase, immutable GREAT occurrence
  and white-center timer. Cadence-scaled jitter tolerance supports 1800 degrees/s.
  Default prompt matching accepts both the legacy icon and the jagged Space key
  seen in the user's 2026-10-24 screenshot (`assets/space_template*.png`). Both
  template canvases are aligned to the ring center. Explicit custom templates
  remain exclusive. The screenshot and synthetic new-arrow occlusion/motion
  checks live in `tests/fixtures/skillcheck_20261024.png` and
  `tests/test_updated_skillcheck.py`; live updated-game accuracy is unmeasured.
- `vd/engine.py`: confirmed geometry, generations, Frenzy transitions and one
  bounded GREAT attempt. `vd/dispatch.py` performs the final capture freshness,
  source identity and LMB checks before `vd/input.py` (Linux) or
  `vd/windows_input.py` sends Space.
  On Linux an evdev hold epoch carries short LMB interruptions through CV and
  the final dispatch gate, including an entire release and re-press between polls.
- Portal capture reserves a 4–12 ms slice before a pending deadline. Vulkan
  and Windows can run one CV call alongside a pending predicted timer. The
  runtime waits for the measurement or the deadline and owns engine state
  and input. A newer complete
  DXGI frame of the same source can validate capture health within the
  prediction's validity window. Windows can use two geometry-confirmed frames
  with unambiguous needles to establish initial motion. Vulkan uses that pair
  for fast acquisition. It allows 950–1,200°/s when the center is due within
  one observed frame interval and the last frame will still be fresh.
  For one missing white arc, Vulkan can reuse recent motion after revalidating
  the same ring and its advancing needle. The missing measurement disarms input.

## Evidence, persistence and decisions

- `vd/calibration.py`: diagnostic same-ring freeze observer; stop accepting
  scenery after prompt loss. The configured response remains 4 ms, provisional;
  only scheduler/output dispatch delay is learned. GOOD is never targeted.
- `vd/recording.py`: asynchronous JSONL decisions/events, per-frame CV timing,
  optional video and atomic start/final manifests. A start manifest remains
  incomplete after a forced process exit. Game verdicts require separate evidence.
  Recorded Linux sessions mirror events through a bounded console queue
  independent of frame processing and the recording writer.
- `tools/audit_solver_coverage.py`: enumerate recordings including missing
  manifests; optional same-ring CV rescoring. `tools/compare_solver_sessions.py`
  compares timing and separately supplied confirmed verdicts. Use
  `--check-generation N` to see the capture, motion and dispatch timeline.
- `tools/benchmark_solver_replay.py`: reprocesses cached measurements from
  completed recordings before historical input. Reports held-out visual
  prediction error and virtual claims before the recorded cutoff.
- `tests/`: fake-input runtime, motion/planner/lifecycle, cached real-frame
  measurements and native capture contracts. `simulator/skillcheck.html` is an
  empirical practice model; `simulator/bench.test.cjs` checks that model.
- `reports/` and `recordings/` are ignored local evidence. Source changes belong
  in versioned files. There is no remote publication or persistent game data API.

## Navigation and checks

Use relevant rows of SCRIPT_INDEX, then targeted `rg`. The metadata-only index
excludes recordings, old recordings, generated reports and dependency folders.
Regenerate with `python3 tools/generate_script_index.py`; `--check` rejects a
stale inventory. No watcher is needed. Full Python validation:
`.venv/bin/python -m pytest -q`; browser model: `node simulator/bench.test.cjs`.
Existing historical design documents are under `docs/superpowers/`; consult only
when the current architecture or a specific decision needs more context.
