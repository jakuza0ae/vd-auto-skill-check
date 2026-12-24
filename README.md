# VD screen solver

`./start-solver.sh` captures the selected monitor, watches a centered 320×240
skill-check area, and sends Space while LMB is held. By default it captures the
monitor and uses the `(800, 420)` area for 1920×1080. You can instead capture
just the game window with `--capture-source window`; that mode centers the same
area inside the selected window.
The predicted aim stays at the center of white, with up to 1 degree of margin
from each boundary. If the center is already passed, it presses immediately
instead of waiting for the trailing edge. The response delay is a provisional
setting inferred from recent CV telemetry, not a confirmed game constant.

It always targets the white GREAT arc on every confirmed check, including
successive checks on a continuous Frenzy ring. GOOD is only a possible observed
result, never an aiming target. If the GREAT deadline is already missed or
tracking fails through the intended press time, it can make one immediate
LAST_CHANCE attempt. Without usable movement from startup it allows 300 ms
for acquisition. Losing the confirmed prompt or ring geometry disarms its
pending press. After a capture gap the solver waits for a fresh motion fit.

A frame gap or phase jump still discards the invalid speed fit. Ordinary duplicate
frames are tolerated using recent capture and motion cadences. A newer native
frame from the same source does not cancel a pending timer. Vulkan also
requires fresh motion if the last consumed frame ages beyond the capture
cadence limit. LMB release,
stale capture and a changed source still block input. Each confirmed
generation permits one press. LAST_CHANCE marks an uncertain or
late attempt at GREAT; its actual outcome can be GREAT, GOOD or MISS.

## Start on Windows

Paste this one command into **PowerShell** on Windows 10 or 11 x64. It installs
beta 8 to your user folder, checks the package and starts the solver in the
same console. The portable package includes Python, OpenCV and the DXGI
worker. [Windows release](https://github.com/jakuza0ae/vd-auto-skill-check/releases/tag/v0.1.0-beta.8)

```powershell
& { $ErrorActionPreference='Stop'; $tag='v0.1.0-beta.8'; $script=Join-Path $env:TEMP ("vd-"+[guid]::NewGuid()+".ps1"); try { Invoke-WebRequest -UseBasicParsing "https://github.com/jakuza0ae/vd-auto-skill-check/releases/download/$tag/install-windows.ps1" -OutFile $script; powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script -Tag $tag; if ($LASTEXITCODE -ne 0) { throw "VD launcher exited with code $LASTEXITCODE." } } finally { Remove-Item -LiteralPath $script -ErrorAction SilentlyContinue } }
```

Switch to fullscreen Roblox on the primary display and hold LMB to activate
Space output. Ctrl+C stops the solver. The console shows the recording folder.
For a timing test, keep event recording on, note visible GREAT/GOOD/MISS results
and send the run's `manifest.json` and `events.jsonl` along with those results.
The manifest separates the planned deadline, keydown and capture stages. If
the final window check crosses a planned press deadline, the log records a
skipped attempt. Actual game grades and distance from the center require video
or direct observation.

You can also download and extract `vd-windows-x64.zip` manually. From the
extracted folder, the first three commands below run without keyboard input.
Keep moving content visible during the capture probe. The last command runs
the solver.

```powershell
./vd.cmd preflight
./vd.cmd capture-probe --seconds 10
./vd.cmd dry-run --seconds 10 --no-recording
./vd.cmd run
```

The worker uses [DXGI Desktop Duplication](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/desktop-duplication-api)
with the standard Roblox launcher or Bloxstrap and supports the ordinary Direct3D 11
renderer. It copies only the centered skill-check region to CPU memory. The solver
receives fresh desktop timestamps and uses the same detector and GREAT timing as
on Linux. Use an unrotated SDR display. When switching display modes, restart the
solver if capture reports a lost source.

Start at the default 60 FPS with event-only recording. At a higher display refresh
rate you can try `--fps 120` and compare received FPS and the p95 desktop frame
age from `capture-probe`, along with Roblox FPS in the same scene with the solver
stopped and running. A faster capture rate can improve timing only when the
display provides fresh frames. FFmpeg is optional and needed for `--video`.

To choose a second display, list the available DXGI adapter and display indices,
then pass the displayed `--device-index` and `--output-index` to `run.py`.

```powershell
./build/windows-capture/vd-windows-capture.exe --list-outputs
./vd.cmd capture-probe --device-index 0 --output-index 1 --seconds 10
```

### Build from source on Windows

In an x64 Visual Studio Developer Command Prompt with C++ tools, a Windows
SDK and 64-bit Python 3.14 installed, run these from the checkout.

```bat
native\build_windows_capture.cmd
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe run.py preflight
```

Use `.venv\Scripts\python.exe run.py` in place of `vd.cmd` for a source build.

## Start on Linux

```bash
./setup.sh
python run.py preflight
./start-solver.sh
```

Select the game monitor in KDE's screen-sharing dialog. With
`--capture-source window`, select the game window instead. Ctrl+C stops the
solver. Decision and timing logs are saved under `recordings/` unless an
explicit `--recording DIR` is supplied. Frame video is off by default; add
`--video` only when you need replay footage. The solver neither reads nor writes
the game process. It analyzes every captured frame while LMB is held and skips
CV while released. The capture worker runs at lower CPU priority than the game.
The provisional game response delay is 4 ms (`--response-delay-ms`, alias
`--lead-ms`), with 20 ms uncertainty (`--response-uncertainty-ms`, alias
`--lead-uncertainty-ms`). Dispatch delay is measured and learned separately;
learning never replaces the configured game response delay. Active check
telemetry is saved even without video; CV outcome labels are diagnostic and do
not establish real game accuracy.

The 4 ms response setting replaces the previous 12 ms default after repeated
early stops in the fast-check recording and the user's confirmation that misses
usually stop before white. It remains provisional. An explicit older delay flag
still overrides this default. The target stays at the GREAT center; phase jitter
tolerance scales with observed frame cadence, while real jumps still reset the
fit. Performance output includes separate active-check CV, processing and source
age summaries so idle frames cannot hide the cost of fast checks.

With Portal capture, the runtime reserves the recent CV p95 plus 1 ms before
an imminent timer, bounded to 4–12 ms. Vulkan and Windows can run a detector
call independently while the runtime waits for a predicted press. Source and
mouse validation still apply. Freeze diagnostics stop at prompt disappearance;
red scenery cannot overwrite a same-ring landing. An atomic incomplete manifest
is saved at session start, so a forced exit retains configuration and provenance.

For focused Codex navigation see `AGENTS.md`, `docs/PROJECT_MAP.md` and
`docs/CURRENT_TASK.md`. Refresh the metadata-only script index with
`python3 tools/generate_script_index.py`; `--check` verifies freshness.

Vulkan capture uses SHM contract v3, three staging slots and a publication
thread. The worker releases completed slots and publishes the freshest frame.
Busy slots skip capture without waiting for the GPU in the present thread.
A consumer renews its lease every 250 ms; capture stops after two seconds
without a consumer. After updating the native layer, manually close Sober and
start `./start-vulkan-sober.sh`, then `./start-vulkan-solver.sh`. The updater does
not restart the game. Older recordings remain readable.

### Quadra/Rosemary Vulkan profile

Quadra can launch the same capture layer through Rosemary when its renderer is
set to **Metal (via Vulkan)**. Build and install the layer in Quadra's data
directory, then set Quadra's Player launch wrapper to the wrapper printed by the
installer.

```bash
./native/vulkan_layer/install_quadra_layer.sh
```

The installer prints a wrapper path inside Quadra's own data directory. Use
that exact path in Quadra's Player launch-wrapper setting. Keeping the wrapper
there also makes it available when Quadra runs as a Flatpak.

The wrapper exports `VD_LAYER_DIR`, enables capture, points brightness detection
at Quadra's `logs/roblox.log`, and adds the Quadra Vulkan manifest directory to
`VK_IMPLICIT_LAYER_PATH`. Start Quadra with Metal (via Vulkan), enter the game,
then run the solver from this checkout.

```bash
./start-vulkan-quadra-solver.sh
```

The Quadra profile keeps the Sober profile unchanged. It uses
`$XDG_DATA_HOME/quadra/vulkan` by default and can be relocated with
`VD_QUADRA_DATA_DIR` or `VD_QUADRA_VULKAN_DIR`. The native layer can also be
pointed at another log with `VD_BRIGHT_LOG`. The installer and wrapper arrange
manifest visibility for native, AppImage and Flatpak data directories. Flatpak
runtime compatibility remains unverified on this machine.

If the game's HUD is enlarged, supply its measured physical scale with
`./start-vulkan-quadra-solver.sh --observe --ui-scale 1.25 --seconds 20` for
Quadra, or use the Sober solver launcher for a Sober session. Observe mode
records detector results without sending input. A nondefault scale uses the
full 256×256 pixels already exported by the Vulkan layer. The solver still
requires the entire ring to fit. The default scale uses the original
320×240 solver frame.

`./start-vulkan-sober.sh` arms a display-only brightness pass in the same layer
(`VD_BRIGHT=0` disables it). The Quadra wrapper keeps this pass off by default
because a full-frame post-process competes with the solver for GPU time. Set
`VD_BRIGHT=1` in the wrapper when you explicitly want it. It turns on only while the
configured Roblox log shows a Violence District join and runs after the capture
copy, so the solver still sees original pixels. Tune it live in
`~/.var/app/org.vinegarhq.Sober/data/vulkan/vd_bright.conf`
(`mode`, `strength`, `lift`, `detail`, `universes`). For Quadra, the live
config is `$VD_LAYER_DIR/vd_bright.conf`.

The default tone is moderate. Set `mode = on` to keep the effect enabled for
every game, or raise the live values up to `strength = 6`, `lift = 0.3`, and
`detail = 3`.

## Compare capture profiles

The default is `quiet`: 60 FPS, capture worker nice 10, and an event-only
recording. The saved `baseline` remains available at 60 FPS and nice 5. To
compare load and responsiveness, stop the current solver before starting
another profile:

```bash
./start-solver.sh --variant baseline
./start-solver.sh --variant responsive
./start-solver.sh --variant quiet
./start-solver.sh --variant fps50
./start-solver.sh --variant fps45
./start-solver.sh --variant fps30
./start-solver.sh --variant deep-quiet
```

`baseline` requests 60 FPS and nice 5 for the capture worker. `responsive`
keeps 60 FPS and requests nice 0; `quiet` keeps 60 FPS and requests nice 10.
`fps50`, `fps45`, and `fps30` lower the capture rate while requesting nice 5;
`deep-quiet` uses 30 FPS and requests nice 10. A higher nice value lets the game
get CPU sooner but can delay frames. Lower FPS reduces capture work but can miss
a fast check between frames. All profiles use the same solver and continue
trying on each check it detects. The chosen profile, requested FPS, and worker
priority are recorded in each session's `manifest.json`.

You can also mix settings for an extra test, for example
`./start-solver.sh --variant quiet --fps 50 --capture-priority 5`.
Explicit `--fps` and `--capture-priority` values override the selected profile.
To compare monitor capture with a smaller game-window stream while keeping the
same solver profile, use `./start-solver.sh --variant quiet --capture-source window`.
Window capture can reduce PipeWire traffic when the game window is smaller than
the monitor; a fullscreen window may have the same cost as monitor capture.
For an opt-in lower-resolution test, run the game windowed at 16:9 and use
`--capture-source window --normalize-window-scale`. The worker crops a region
scaled to the window and resizes it to the solver's 320×240 input. This
normalization happens after PipeWire supplies the window image; it reduces
capture traffic only when the selected game window itself is smaller than the
monitor. A fullscreen 1920×1080 window still arrives as 1920×1080. The source
must be at least 960×540; upscaling does not restore detail, so verify actual
skill checks before relying on this mode. The stop summary reports both the
selected source dimensions and the 320×240 frame dimensions passed to the
detector.

On KDE Wayland, `--capture-source region` is a separate experimental mode that
asks KWin to crop a 180×250 strip around the two observed check positions before
it enters PipeWire:

```bash
./start-solver.sh --variant quiet --capture-source region
```

This avoids sending the full monitor image to the solver and cuts another 41%
from the 320×240 solver input. The detector offsets its two known search points
into the cropped strip. It builds a small
native helper on first use and registers its hidden KDE desktop entry. It needs
Qt 6, KPipeWire, PipeWire, Wayland client headers, and the Plasma screencast
protocol development file. It uses KWin's private unstable region protocol, so
it is limited to KDE Wayland. In multi-monitor layouts it captures the display
at workspace position `(0, 0)` when available. The requested ROI is scaled from
the 1920×1080 reference layout. Use `--capture-source window` if that does not
match the display running the game. Keep the solver output from a real run: a
faster capture cadence does not by itself prove that a skill check was hit.
`capture_source_size` is the full display mode; `capture_frame_size` is the
image sent to the detector (320×240 for monitor/window capture, 180×250 for
region capture).

Frame recording is off by default to avoid the frame copies and FFmpeg encoder
during play. Decision events and performance statistics are still recorded.
During recorded Linux sessions, a slow console can delay or omit mirrored
event lines. The recording writer is independent. The manifest's
`performance.console_events` reports the state of the console output.
Use `--video` when you need a video for replay or inspection, for example:

```bash
./start-solver.sh --variant quiet
./start-solver.sh --variant baseline --video
```

`--no-video` explicitly disables image recording. Decision and timing records
remain available for inspecting each recorded active frame. Pixel replay
requires `--video`. If the encoder fails after startup, the solver continues
recording decisions and timing in JSONL. `video_error` in the manifest explains
why the session cannot be replayed from video.

## Browser test bench

Run `./start-practice.sh` (or `./start-practice.sh --solver-test`). Open the
browser at a 1920×1080 viewport; F11 may be needed. The synthetic red pointer
and white/black zones appear at the exact
screen coordinates the solver captures. Hold LMB to activate the solver; press
F to start or stop a Frenzy sequence. The bench is for testing screen detection
and input timing, not proof of an in-game hit. Its Space response delay defaults
to 35 ms; set it to 4 ms to match the solver's current default, or to the
same value as your explicit `--response-delay-ms` setting.

## Replay and diagnostics

```bash
python run.py replay --recording recordings/SESSION
python run.py summary --recording recordings/SESSION
python tools/audit_solver_coverage.py recordings/SESSION
node --test simulator/*.test.cjs
.venv/bin/python -m pytest -q
```

Replay reprocesses recorded video and timestamps, but virtual presses change
what would happen next, so later video is counterfactual. Pending replay timers
check recorded frame freshness, source changes and sampled mouse state. Replay
still uses idealized wakeups and cannot reproduce a live capture lock or OS
input delivery. A CV landing label
only describes where the visible needle appeared to stop; it is not a
confirmed game result. The coverage audit separates predicted attempts from
`BLIND_NO_NEEDLE` and `BLIND_NO_MOTION` attempts. Performance output includes
frame age, delivery gaps, processing time, CPU shares for the main process and
PipeWire capture worker, capture skips, and recording drops. It excludes the
optional video encoder. Percentiles use the last 600 frames; `lifetime_max`
keeps the largest spike from the full run. A real-game run with visible results
is required to establish GREAT rate and game lag.

## Check game results and presentation pauses

Native present interval counters are recorded once per second in `events.jsonl`
when using Vulkan capture, including sessions without video. The first native
snapshot is used as a baseline; historical counters before recording are excluded.
Percentiles use 1 ms buckets (the last bucket is 255 ms or longer). These measure
intervals between the game's Present calls, not GPU execution or display latency.
`vulkan_native_roi_delivery` also counts presents and published pixel regions
between native snapshots that share a producer and show an attached consumer.
This measures native publication. Python processing and check results have
separate counters.
`vulkan_solver_status` shows the latest periodic runtime snapshot, including
processed frames, held-button frames, detector reasons and input counts. It
is available in the JSONL log while the solver is still running.

Read one session or compare two sessions:

```bash
.venv/bin/python tools/compare_solver_sessions.py recordings/AFTER
.venv/bin/python tools/compare_solver_sessions.py recordings/BEFORE recordings/AFTER
.venv/bin/python tools/compare_solver_sessions.py recordings/AFTER --check-generation 21
```

Repeat `--check-generation` to inspect several checks. The detail lists events
and the saved measurements within 100 ms of its named timeline anchor. It uses
keydown when available. Without keydown, it can show the rejection, claim, or
the frames around loss of tracking. Missed-ring diagnostics preserve the plan
and motion before the last loss of visibility in the check. The report keeps
source time, decision time and time spent in CV available where recorded.
Neighboring generations are labeled so a Frenzy target change is visible.
When consecutive frames of the same source and check show the needle crossing
the center before input is requested, the report estimates the visual crossing
and compares it with the motion forecast. It also lists the two frames that
bracket the estimate. This uses visual telemetry only.

`continued_motion_after_key` reports a crossing after the recorded keydown
followed by two advancing measurements beyond the white arc. The evidence
requires consecutive frames of the same source, check and button hold.
It identifies visible motion after output and leaves the game grade unknown.

Compare forecast quality on the same completed telemetry recordings across
solver revisions. This uses cached measurements and works without video:

```bash
.venv/bin/python tools/benchmark_solver_replay.py recordings/SESSION_A recordings/SESSION_B
```

The benchmark holds out a later single-needle observation 22–42 ms after
each fitted sample, with both observations available before historical
input. It measures visual angle error in degrees and reports early acquisition
and established fits separately. It starts each check with fresh tracking,
so live Frenzy can have more motion history. The virtual timer uses the
session's configured response. Checks whose
virtual timer has no claim before historical input are censored. Game
grades require separate evidence.

`missed_ring_virtual_claims` covers completed rings with no solver claim or
keydown in the log. This pass stops at the last observed held frame before the
end or an input interruption. `missed_ring_candidates` lists the checks where
the current timer would have attempted the same target.

The Windows report includes the DXGI stages in clock order, the time before
and inside SendInput, and predicted center offsets. The report separates
intended targets, CV predictions and manually confirmed verdicts. Without
verdict annotations, game results remain unknown. Export a
CSV template, fill `outcome` with GREAT/GOOD/MISS only when the game's verdict is
visible, and put the recording timestamp or other supporting observation in
`evidence`. Leave unresolved checks as UNKNOWN.

```bash
.venv/bin/python tools/compare_solver_sessions.py recordings/AFTER --write-outcome-template after-outcomes.csv
.venv/bin/python tools/compare_solver_sessions.py recordings/BEFORE recordings/AFTER --outcomes-before before-outcomes.csv --outcomes-after after-outcomes.csv
```

For a presentation timing baseline with the solver stopped, this sampler reads
the native status without renewing a consumer lease or enabling capture:

```bash
.venv/bin/python tools/sample_present_timing.py baseline-present.jsonl --seconds 60
```

Pass that file as `--native-before baseline-present.jsonl` to the comparison.
Use the same scene and settings. Older layer versions lack the histogram; the
report leaves presentation timing unavailable instead of estimating it from
capture FPS. Manual verdict annotations are not automatically verified against
video by the comparison tool.
