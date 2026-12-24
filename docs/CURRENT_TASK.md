# VD Solver v0.1.0-beta.8 — 2026-12-24

- Publish from `experimental/vulkan-capture-poc`. README points to beta 8.
  This version includes timing and motion changes in `vd/`, Vulkan capture,
  Quadra launchers and the replay benchmark. Local recordings stay private.
- A clean export passed 580 Python, 4 native layer and 4 simulator tests.
  One Win32 test and two opt-in Flatpak checks were skipped on Linux.
- The first Windows run failed in two Vulkan hold tests. They now substitute
  the input backend before import in `tests/test_rare_miss_regressions.py`.
  Both pass with `evdev` unavailable. The runtime is unchanged by this fix.
- Use the Windows package verification run for this commit and the matching
  GitHub release assets. In-game center accuracy still requires live evidence.

# Full solver audit and Vulkan center accuracy, 2026-11-28

## Disambiguating the initial needle from two frames

- During cold geometry confirmation, keep the first frame's red candidates.
  Prefer a unique clockwise match within the physical travel bound after
  excluding candidate endpoints that also have a near-stationary match.
  A visual tie retains contrast-based acquisition. Frenzy motion continuity
  and the existing fast-seed eligibility are preserved.
- A synthetic test tracks a weaker moving needle past 360° despite a stronger
  stationary red line and claims once at the white center. A control keeps two
  nearby stationary lines from being paired into apparent motion.
- The cached replay of `20261011_171006_990250` #67 changes from a fallback
  to a predicted press at the center of the correct revolution. The archival
  timing model uses 35 ms of lead and does not establish a game verdict.
- This was the only change in first virtual press time or mode across 3,377
  cached traces from 112 Vulkan recordings. 577 Python tests and four
  simulator tests passed. One test requires Win32.

## Clockwise phase on motion reacquisition

- The motion tracker retains the timestamp of its last accepted phase when
  resetting the fit. Reacquisition rejects a phase advance beyond the speed
  limit and 2° pixel tolerance. The same check allows a real wrap when the
  gap supports it. The first point alone still cannot establish speed.
- A regression advances at 300°/s, rejects two brief backward readings and
  resumes tracking. Previously a 3° backward reading after reset became a
  357° forward jump and triggered a virtual fallback 93.3 ms before the white
  center. The corrected route plans for the center. Controls cover wraps with
  60° and 220° travel across feasible gaps.
- A/B over 3,377 cached check traces from 112 Vulkan recordings changed one
  virtual press time. In `20261011_171006_990250` #67, the cold-start replay
  had anchored to an extra candidate near 91° and interpreted the moving
  needle approaching 355° as already past the 135° goal. The new fallback
  moved 331.1 ms later, to 24.9 ms before the historical claim. This still
  exposes a candidate-selection error in the cold replay. No game grade
  is available for the virtual attempt.
- 575 Python tests and four simulator tests passed. One test requires Win32.

## Claim logging after the time-sensitive input call

- The engine queues the immutable plan at claim time and converts it to a
  journal dictionary when events are drained. The timestamp, event order and
  recorded fields are preserved. Final input checks still run before Space.
- With 2 ms injected into claim serialization and 1 ms left in the session,
  the old path rejected the mocked keydown. The new path sends at the original
  virtual time. Existing tests cover lateness in the mouse check and output.
- In a paired local benchmark with 9,500 mock sends per variant, median time
  to the fake output dropped from 20.11 to 10.81 µs and p95 from 26.60 to
  14.03 µs. No game timing or grade was measured in this benchmark.
- 572 Python tests and four simulator tests passed. One test requires Win32.

## Replay of the fallback timer between frames

- Video replay shares the runtime's eligibility check for a fallback timer.
  It virtually dispatches between frames when the timer falls before the next
  recorded receipt. Once a new frame arrives, the fallback waits for its
  observation. The virtual dispatch checks freshness and held input.
- A/B on cached measurements from five historical fallback checks recovered
  two matching fallback decisions within 0.22 ms of the historical claim
  (#49 on 11-26 and #36 on 11-28). The old replay was 10.4 ms late on #49
  and missed #36. On #50 from 10-18, the current freshness check rejected
  a 48.04 ms old frame and removed a later virtual claim. The two 10-15
  checks kept their predicted claims from the current motion model.
- These results measure replay timing on recorded CV data. The checks have
  no confirmed game verdicts. The runtime's press policy is unchanged.
- 571 Python tests and four simulator tests passed. One test requires Win32.

## Absolute deadline during Vulkan frame waits

- Vulkan capture now caps the frame wait at the scheduled press time. A
  scheduling pause between computing the timeout and entering capture no
  longer adds a second delay. The caller's earlier timeout still wins.
  Capture still checks for a new frame, and dispatch still validates the
  source, freshness and current mouse hold.
- With a 3 ms timer and an injected 2 ms handoff pause, the prior reader
  returned about 2 ms late. It now returns at the timer. With a 6 ms pause,
  the old reader spent another 3 ms waiting; the fixed reader returns on
  entry when no new frame is available. This uses virtual time.
- 568 Python tests and four simulator tests passed. One test requires Win32.
  The running solver still uses the earlier build.

## Dispatch after applying a completed detector result

- When a fresh measurement makes a press due, the runtime dispatches after
  applying the result and before collecting statistics for the frame. Source,
  hold and deadline checks still run at dispatch. In a virtual-clock regression,
  a 10 ms statistics delay shifted an immediate press by 10 ms before the fix.
  Dispatch now occurs at the original virtual deadline.
- Per-check reports expose detector completion and time from completion to
  observation. In the earlier live session, check #128 took 4.09 ms between
  those marks. This measures the delay between stages. The recording gives
  no breakdown of its causes or confirmation of the game's verdict.
- 565 Python tests and four simulator tests passed. One test requires Win32.
  The running solver still uses the earlier build.

## Recover motion after a one-frame white arc dropout

- A missing Vulkan white arc immediately disarms input. An established fit
  may survive one frame with a visible prompt, the same center and one moving
  needle within 3° of its forecast. The next fresh frame must revalidate
  the same arc and advancing needle while a timely center press is possible.
  The fit is discarded on a further loss, source change or new mouse hold.
- Revalidation checks travel from the sample with no white arc to the
  restored sample. It rejects a reversal, stop, or step above the physical
  speed limit with pixel tolerance, even if both readings match the earlier
  forecast. Regression cases cover all three and retain valid recovery.
  A wraparound control recovered the 361° target at the expected time.
- The archive had 52 isolated `NO_TARGET` frames and no similarly bracketed
  `NO_PROMPT` frames in the scan. At 700°/s and 60 FPS, a rendered arc dropout
  moved simulated output from 9.20° late to 0.13° from center. The runtime test
  uses the real detector with a virtual clock and simulated input.
- Across 3,377 archived checks in 112 Vulkan recordings, the first virtual
  press decisions matched. 564 Python tests and four simulator tests passed.
  One test requires Win32. There is no in-game result for this change yet.

## Ring endings without a keydown

- `MISSED_END_DIAGNOSTIC` retains the plan, motion and time of the first
  unusable observation in the final spell of lost visibility. A recovered
  ring starts fresh evidence. A new mouse hold or source clears the snapshot.
- `--check-generation` now shows a frame timeline without keydown. It anchors
  on input rejection, claim, or the loss of visibility, and uses the last
  visible frame for older missed-end logs. The planned press in #117 and #122
  was about 205 and 430 ms after the first absent sample respectively. In
  #133 the reacquired needle was stationary and no motion timer was armed.
- Verification: 553 Python tests and four simulator tests passed. One test
  requires Win32. The game and the earlier solver session stayed open.

## Windows Space release after a late callback

- Windows now releases an overdue Space pulse before considering the next
  keydown. It rechecks focus, physical Space and the input deadline after
  release. A stale callback cannot release a newer pulse. The 80 ms hold
  and busy handling for overlapping pulses are preserved.
- A mocked delayed callback reproduced dropped attempts. Controls cover a
  successful next press, a deadline expiring during release, focus loss and
  Space remaining down. The running Linux session had 128 keydowns and no
  `INPUT_BUSY` events at the sample. No Windows game input was sent.
- The archive scan found no logged `INPUT_BUSY` and no recorded physical
  DXGI input. The shortest successful Vulkan spacing was 43.68 ms.
  548 Python tests and four simulator tests passed. One test requires Win32.

## Visible motion past the white arc after keydown

- `compare_solver_sessions.py --check-generation` now reports a visual center
  crossing after logged keydown completion when two further advancing samples
  put the needle beyond the white arc. It requires consecutive frames with
  matching source, geometry, generation and mouse hold. Check #71 crossed at
  +3.42 ms and was still moving at +31.02 ms. Game input receipt is unknown.
- Scanned 133 sessions from both recording trees. Of 2,259 checks with source
  metadata, the new diagnostic appeared in #71 and two older UNCONFIRMED checks.
  Older logs without source identity cannot support this diagnostic. 544 Python
  tests and four simulator tests passed. One integration test requires Win32.

## Imminent center during Vulkan acquisition

- When the first two geometry-confirmed frames span at least 25 ms, Vulkan
  also starts a fit at 950–1,200°/s if the press is due within their interval
  and the frame is still fresh at the deadline. An unrestricted lower limit
  lost three hits in the variable-speed sample. Without the freshness gate,
  one early timer would clear its fit just before the next usable frame.
- The final rule gained 6 white hits in 240 constant-speed rendered scenarios
  and 7 in 448 variable-speed scenarios, with no lost hits in those cohorts.
  At 1,100°/s and 30 FPS, three isolated mmap runs with 6/12/18 ms delivery
  delays landed within 0.45° of the white center. The first virtual press
  decisions matched over 3,377 archived checks from 112 Vulkan recordings.
  534 Python tests and four simulator tests passed. One test requires Win32.
- The older live build logged 124 keydowns at the sample. In check #71, two
  pixels bracketing the center place the crossing about 3.4 ms after uinput
  completion. The needle kept moving. Time of game input receipt and the actual
  grade are unknown. Two rings disappeared ahead of the predicted press.

## Fast Vulkan acquisition from the geometry confirmation pair

- Vulkan now seeds motion from the two confirming frames when both contain
  exactly one needle and the measured forward travel is consistent with
  1,200–1,800°/s, allowing the existing 1° endpoint tolerance at the upper
  bound. The original source, mouse, freshness and dispatch gates still apply.
- Through real mmap and the system clock, the temporary SHM test at 30 FPS
  and 1,800°/s with 6/12/18 ms publication delays improved the three virtual
  results from 12.16–35.43° late to 1.49–1.66° late, inside the white arc.
  In the initial build, the 278, 700 and 1,300°/s trials all hit the white arc.
- A/B over 3,377 checks in 112 archived Vulkan recordings changed three
  virtual press times, all earlier by 7.55–16.42 ms, with the same mode and
  number of attempts. Two have no pre-input crossing bracket. The third
  remains past the visual white sector. Game grades are unavailable.
- Verification: 531 Python tests and four simulator tests passed. One test
  requires Win32. The running Sober and earlier solver process stayed open.

## Vulkan conversion after a late timer wake

- In the older live run, #17 received a new frame 0.34 ms after the intended
  press. #19 spent 1.49 ms before the dispatch claim and 0.29 ms from claim
  through uinput completion. That log does not isolate the late wake's cause.
- Vulkan can defer conversion of a newer same-source frame for up to 1 ms
  after the intended press while the white, capture and session deadlines
  still allow the timer. A changed source or expired deadline processes the
  new frame first. In the regression, a wake 0.34 ms late no longer incurs
  the simulated 6.53 ms conversion before dispatch.
- Verification: 526 Python tests and four simulator tests passed. One test
  requires Win32. The older live run still had 20 CV_GREAT labels and no
  independently confirmed game grades at the latest sample.

## Detector and capture wait performance

- Read-only live sampling found zero identical grayscale frames in 343 ROIs.
  The 330 prompt-negative frames took 1.68 ms median and 2.27 ms p95 detector CPU.
- On the same 180 live images, shared correlation normalization reduced median
  coarse-search CPU from 0.95–0.96 ms to 0.90 ms and raised p95 from 1.01–1.02 ms
  to 1.07–1.10 ms. Shared FFT also raised p95 in controlled inputs. Kept the
  existing detector. A temporary SHM A/B used 2 and 6 ms idle polling. The longer
  interval saved 1.3–1.4 points of one CPU core and delayed the first recovered
  frame by up to 3.8 ms more. Kept 2 ms.
- The earlier live build reached 20 CV_GREAT labels. Their visual stop was a
  median 1.14° from the white center and at most 2.30°. Actual grades are unknown.

## Vulkan recovery waits for usable pixels

- In the live 3.39 s gap, native present and ROI counters both stopped and
  resumed under the same producer. No ring was active during the gap.
- The wait notice now follows fresh Vulkan frames even if stale deliveries
  continue. Frames that are too old or ahead of the clock skip CV, and a
  valid timestamp is required to report recovery. The manifest counts skips.
  Mocked capture reproduces the old missing notice and checks one recovery.
- From 13 live checks on the older build, 922 pre-input forecasts over 22–42 ms
  had median absolute error 0.17° and p95 0.68°. This measures the visible
  needle forecast. Actual game grades still need independent evidence.
- Verification: 523 Python tests and four simulator tests passed. One test
  requires Win32. The running solver had 14 CV_GREAT labels at the final sample.

## Recheck newly arrived Vulkan pixels before a fallback

- When publication blocked a due fallback, the legacy pre-CV wait could
  claim it on the next frame before checking whether the ring survived.
  Vulkan now applies the new observation first. Fake-clock checks reproduce
  the obsolete claim on prompt loss and verify a surviving fallback still fires.
- The older live session showed 11 keydowns, nine predicted and two fallback,
  with 11 CV_GREAT labels. In #7 the revised intended press time had already
  passed when the latest observation arrived; the immediate fallback used it.
  A separate archive scan found 94 attempts with no fit or CV label. None had
  a clean post-input move followed by a stable suffix under the conservative probe.
- Verification: 521 Python tests and four simulator tests passed. One test
  requires Win32. The running solver still uses the earlier build.

## Vulkan freshness at low frame rates

- The Vulkan gate uses the median of recent applied frame intervals before
  the decision, independently of the needle fit. A new source or an 80 ms
  gap resets this history. Until three intervals arrive, the default is 40 ms.
  Both fallback forms accept 50 ms at 30 FPS and reject 70 ms. At 60 FPS
  they still reject 50 ms. Fake input also checks the native send deadline.
- Across 3,377 cached checks from 112 recordings, six virtual decisions
  changed. In `20261002_193440_174077`, a predicted attempt 63 ms before
  a frame 0.4° from center became a fallback 1.6 ms after that frame's
  timestamp. The other changed decisions include one added attempt, three
  suppressed attempts and one rescheduled fallback. No game grades inferred.
- Verification: 519 Python tests and four simulator tests passed. One test
  requires Win32. The older live build recorded seven keydowns and seven
  CV_GREAT labels. The latest build and in-game grades still need live proof.

## Vulkan fallback requires fresh capture

- The final capture-stall check now covers both forms of the GREAT fallback.
  Fake-input tests reproduced Space on a 50 ms old frame after tracked motion
  was unavailable. Both stale cases are blocked and both fresh cases pass.
- Cached A/B across 112 recordings and 3,377 checks removed two virtual
  fallback attempts and delayed another by 45.7 ms. Seven historical Vulkan
  fallbacks had known frame ages of 44.7–73.2 ms. Their recent capture intervals
  varied substantially, so compare frame age with source cadence before
  treating those seven as capture stalls. Game verdicts remain unavailable.
- Verification: 513 Python tests and four simulator tests passed. One test
  requires Win32. The older live solver logged two predicted keydowns at the
  4 ms response setting, 0.23 and 0.36 ms after their intended deadlines.
  Both were CV_GREAT. The game verdicts and latest build still need live proof.

## Time-limited runs

- `--seconds` also bounds the final mouse check and native Space request.
  Fake-clock regressions reproduced a late keydown at each stage and now
  verify that both paths suppress it. Sober was open and the live Vulkan v3
  buffer advanced during a read-only check. The older solver was still running.
- Verification: 509 Python tests and four simulator tests passed, with one
  Win32-only skip. The active recording had zero skill checks or Space requests.

## Rendered Frenzy through the runtime

- The timer integration now runs the actual image detector and Vulkan-mode
  scheduler on two rendered Frenzy checks at 700°/s / 60 FPS and 1300°/s /
  30 FPS. The test models 2–4 ms frame-delivery jitter and a 4 ms game
  response. Each of the four virtual keydowns lands in its white sector
  and occurs between frame deliveries. Capture, clocks and input are mocked.
- The active solver used 8.7% of one CPU core in a three-second idle sample.
  A same-pixel benchmark put existing conversion p95 at 30.8–33.6 µs.
  Zero-filling only the borders or using OpenCV padding both increased it,
  so the existing conversion stays. No recent live skill-check verdicts.

## Vulkan reader latency with a pending timer

- Vulkan polls shared memory every 0.75 ms during a pending timer and keeps
  its 2 ms idle cadence. The final millisecond of spin polling is now reserved
  for a wait that actually reaches the input deadline, or an explicitly short
  wait. Capture freshness and the dispatch gate still apply.
- A separate read-only `VulkanCapture.next()` ABBA sample on the live SHM
  measured publication-to-BGR p95 of 4.30 / 3.07 ms at 2 ms polling and
  2.47 / 1.76 ms at 0.75 ms. The sample used 154–203 frames per arm, after
  warmup. Process CPU varied between arms. This is delivery latency, not
  an FPS or game score measurement. The user's solver kept its capture lease.
- Verification: 505 Python tests and four browser tests passed. One Win32-only
  test was skipped. No game checks were logged in the active session.

## Live Vulkan solver status

- Recorded Vulkan runs now write `SOLVER_STATUS` roughly every five seconds,
  away from input deadlines. It exposes cumulative received and held frames,
  detector reasons, mouse health, capture wait state and input counts. The
  comparison report shows the latest sample. The event stays in JSONL.
- The older active process received native frames but logged no rings or
  attempts. Its code predates the live status event. No live process was
  restarted or sent input.
- Reviewed the 65 episodes from the missed-ring audit that produced no
  same-target virtual claim. Of these, 48 mainly reported `RING_NOT_VISIBLE`
  in the historical observations, 10 had no held rows, six mainly reported
  `PREDICTED` and one reported `PLANNED`. In all six `PREDICTED` checks the
  last saved plan's deadline was later than its freshness expiration.
- Verification: 504 Python tests and four simulator tests passed, with one
  Win32-only skip. The script index is current.

## Archived rings with no recorded input

- The cached benchmark now reports completed `RING_ENDED` checks without a
  recorded claim or keydown. It uses the original target and stops at the
  last available observation before the end or sampled button interruption.
  These results are separate from the forecast cohort with historical input.
- Across 37 recordings with 90 eligible rings, current code produced 14
  predicted and 11 fallback virtual attempts. It produced none in 55 cases
  and had insufficient observations in 10. In `20261013_221243_502612`,
  historical #4 now generates a predicted attempt and #3 and #8 generate
  fallback attempts. The tool identifies candidates, not gameplay outcomes.
- 25 targeted comparison and benchmark tests passed. The active run was left
  alone. A one-off reader saw 30 fresh ROIs with no prompt and a maximum
  prompt score of 0.357. No recent game verdict was found.

## Current solver run and native frame publication

- The active session `20261129_113751_100284` matches the current solver digest
  and installed native build `2144c68b0cd80756`. A sample covered 149 native
  intervals with 17,817 presents and 17,817 published ROIs. At the sample there
  were zero detected checks, keydowns or recorded game verdicts.
- The comparison report now includes native ROI publication counters, omitting
  the pre-attachment counter history and intervals spanning a producer change.
  The computation shares the existing single-pass native telemetry read.
  The report distinguishes this stage from Python processing and game verdicts.
- All 20 targeted comparison and benchmark tests passed. Heavy offline tests
  were avoided during the user's active solver run.

## Visual crossing before the input request

- The older 22:16 session finished with eight keydowns at 0 ms configured
  response and six CV_GREAT, one CV_GOOD and one CV_MISS. No game verdict
  was recorded. The installed Vulkan source is still active but no newer
  gameplay recording appeared.
- The session comparison can now interpolate the center from two consecutive
  recorded frames with one needle, matching source, target and button hold.
  Both timestamps must precede the input request. The report keeps the frame
  bracket, geometry provenance, visual crossing and forecast error available.
- In check #4, CV put the crossing 1.29 ms before KEYDOWN completion; the fit
  predicted it 0.32 ms earlier than that interpolation. In #7 the values were
  3.38 ms and 0.85 ms respectively. A CV_GREAT and a CV_GOOD both had a visible
  pre-input crossing. Six crossings were eligible across 136 recent keydowns.
  The sample supports timing attribution and does not establish game response.
- Verification: 497 Python tests and four browser tests passed. One
  Windows-only test was skipped. The script index is current.

## Vulkan liveness after startup

- Failure to renew the consumer lease now interrupts frame waits and rejects
  cached predictions. Cleanup closes the lease and the mapping and preserves
  the original failure if the final lease write fails too.
- Three seconds without a frame emits one `CAPTURE_WAITING`; the first new
  frame emits `CAPTURE_RESUMED`. Temporary starvation keeps the reader open
  for automatic recovery. The timer still uses its existing freshness gate.
- The prior failure reproduced in two temporary SHM tests. Fake-clock runtime
  tests verify a single waiting/resumed pair across a 3.5 s gap and zero
  input claims. Sober stayed open. No newer game-check recording was found.
- Verification: 489 Python tests and four browser tests passed. One
  Windows-only test was skipped. The script index is current.

## Fresh Vulkan frame on solver startup

- Live Sober had a valid v3 header with PIXELS_READY and an ROI more than
  96 seconds old after the previous reader left. Runtime accepted such an
  ROI as its first frame and could appear ready before new pixels arrived.
- Vulkan startup now waits within its existing 65 s budget for an ROI that
  satisfies the same age bound as the planner, before opening input or CV.
  The manifest records rejected startup frames and first accepted frame age.
- A second live `--observe` run skipped one stale snapshot and accepted a
  4.86 ms old frame. It processed four frames in three seconds, with no error
  and no ring prompt. Sober stayed open. Fake capture tests cover arrival
  of fresh pixels and exhaustion of the wait with only the cached frame.
- Verification: 486 Python tests and four browser tests passed. One
  Windows-only test was skipped. The script index is current.

## Live Sober capture and Linux mouse disconnects

- User requested opening Sober. The tool shell reaped the background launcher,
  so Sober was opened as a transient desktop-user service with the same Vulkan
  options. `start-vulkan-solver.sh --observe` processed 113 live Sober frames
  in three seconds without an error. Native telemetry verified installed digest
  `2144c68b0cd80756`. All frames were `NO_PROMPT`, so check accuracy and input
  delivery are still unverified. Sober remains open.
- Linux mouse monitoring now drops an individual failed evdev source while
  keeping healthy sources. Every read failure increments the hold epoch to
  cancel older pending Space. Losing the last source still disarms input.
  Startup accepts the remaining sources if a candidate disappears during its
  initial button query, and keeps the probed file descriptor for the reader.
- Four old `MOUSE_UNAVAILABLE` ring endings lack device-level evidence. The
  all-device failure from one read error was independently reproduced with
  mocked devices. No physical input was used for testing.
- Verification: 484 Python tests and four browser tests passed, with one
  Windows-only test skipped. The script index is current.

## Replay capture and input boundaries

- Video replay formerly polled the planner with no capture freshness gate.
  It also could service a pending timer before processing a replacement
  source or released button already present in the next row. Replay now
  uses the live dispatch gate with virtual capture and mouse state, honors
  recorded receipt, consumption and observation times, and disarms pending
  input on sampled source or hold changes. Wakeups still use ideal timing.
- A/B on three complete pixel streams (5,275 frames) isolated the capture
  gate. Two recordings with Frenzy kept 36 chained virtual claims across
  17 and 58 total claims. The third changed from 14 to 13 claims after a
  stale capture was rejected. These recordings contain no game verdicts
  for any counterfactual claim.
- Tests cover a fresh frame, capture stall, early CV observation, replaced
  source, released LMB and release/re-press. Changes are confined to replay.
- Verification: 482 Python tests and four browser tests passed. One
  Windows-only test was skipped. The script index is current.

## Publication retry across runtime paths

- A due predicted plan could hit a busy publication in the timer helper,
  then dispatch after the five-millisecond retry limit from another runtime
  path. The gate now remembers which plan version hit busy while due and
  enforces the same deadline through the native send gate. A newly confirmed
  plan and a pre-deadline busy sample do not inherit that retry limit.
- Fake-clock tests cover a 4 ms retry, a 6 ms retry, time spent inside the
  mouse gate, and recovery with a new plan. The old code reproduced the
  unwanted 6 ms dispatch. No in-game verdict was used.
- The archive contains two logged CAPTURE_STALLED checks. In both the first
  available measurement came back after the previous modeled window, so
  the freshness gate remains unchanged. A fixed-point remap changed 371
  of 400 measured outputs. An exact ring reduction gave no consistent CPU
  p95 gain in A/B/B/A. Kept the current detector paths.
- Verification: 476 Python tests and four browser model tests passed. One
  Windows-only test was skipped. The script index is current.

## Sober relaunch and shared-buffer ownership, 2026-11-29

- User installed the current v3 layer. The old instance destroyed its
  swapchain, device and instance, but held the writer lock. The next Sober
  instance arrived 420 ms later, failed the lock once and used `capture=NO`
  throughout. Its launcher message conflated stopped frames and old ABI.
- Native capture now acquires the writer lock on a supported swapchain,
  retries from the existing capture worker while eligible pixels are being
  presented, and releases the lock at last-instance teardown. No live writer
  is displaced. Ownership transfer retains the inode, updates the epoch, and
  discards old pixel readiness. The launcher reports ABI and readiness separately.
- Isolated headless RADV verified contention, 36 frames from the first
  producer, then three from the already-running replacement, starting at
  sequence 37. ROI pixels matched within one color level. The fixed layer
  is installed in Sober's Flatpak extension; previous files backed up at
  `/tmp/vd-layer-rollback.dRa8yw`. No Sober process was started by the check.
  Capturing this revision in the actual game is still unverified.
- A separate isolated headless fixture inside the real Flatpak sandbox read
  the installed layer digest `2144c68b0cd80756`, captured frames 1 and 2,
  and matched the RGB values within one color level. It used a private SHM.
- Verification: 471 Python tests, four host Vulkan layer checks, and four
  browser model tests passed. One Win32-only and two opt-in Flatpak tests
  were skipped. Installed library bytes match the tested source digest.

## Optional video encoder and JSONL retention

- Seven older manifests show FFmpeg exit 255 during interruption. They provide
  no evidence of a lost active input. A separate child-process fault reproduced
  the current recorder rejecting further events after FFmpeg exited mid-session.
- Encoder startup, pipe and finalization failures now disable only video.
  Frames and events continue to JSONL. The manifest records `video_error`
  separately from a JSON writer error, marks the requested video incomplete
  and rejects attempts to replay missing pixels. The CLI summary exposes the
  same error. FFmpeg stderr uses a temporary file and reports its last 4 KiB.
- With an immediately exiting encoder, a rendered check produced one virtual
  claim and retained all 49 submitted frame rows and BEGIN, PRESS_CLAIM and END.
  Focused tests cover mid-stream and finalization failure and verify that an
  actual JSON writer failure still reports a writer error.
- Normal MP4 write/read and an encoder emitting 128 KiB of stderr both passed.
  Full validation passed 469 Python tests with one Win32-only skip and all
  four browser model tests. The script index is current.
- A child that stayed alive and refused stdin used to block JSONL and
  normal close. One per-encoder watchdog now bounds pipe write/close to
  500 ms and ends the blocked encoder. The test saved all pending events
  and accepted another while still recording. Real FFmpeg encoded and
  decoded 12 control frames in sequence.
- Latest validation: 472 Python tests and four browser tests passed. One
  Windows-only test was skipped.

## First late wake while GREAT is still open

- Async CV previously stopped checking a pending timer at center +5 ms even
  if the timer had never reached the final gate. The first check now uses the
  existing GREAT deadline and capture validity. Once a busy publication is
  encountered, retries retain the 5 ms limit. A completed measurement still
  wins, and the final gate still verifies the capture and mouse state.
- Replayed archived check `20261128_221648_746644` #1 using its actual plan,
  frame metadata and recorded CV submission timestamp. The wake was 6.108 ms
  past center and 7.794 ms before the model's inset window ended. The old
  guard made no virtual claim and the current guard made one at the modeled
  offset +1.92°. Completed CV and released LMB yielded zero. The game
  recording is from the earlier build and does not show its actual verdict.
- Synthetic clock controls cover the first late wake, an expired window,
  ready CV, and both late and earlier busy publication. All 96 focused tests
  passed. The full suite passed 466 Python tests with one Win32-only skip.
  All four browser model tests passed, and the script index is current.

## Fast motion at the acquisition limit

- At 1800°/s and 30 FPS, two rendered needle observations overestimated
  angular travel by 0.804°. The first speed estimate was 1824°/s and the
  early fit rejected it. The early upper bound now tolerates 1° of travel
  error over its complete span and clamps accepted speed to 1800°/s.
  The settled fit is unchanged, and true 1900°/s still fails the test at
  12.5 and 33.3 ms observation spans.
- With a known synthetic 4 ms response and independent angle scoring,
  the 1800°/s, 30 FPS case changed from a 124.80° miss to two consecutive
  white-sector attempts at +3.00° and −0.28°. The archived A/B retained
  identical motion estimates on 35,502 held frames. 114 focused tests passed.
- A separate headless RADV app presented a rendered ring through the built
  layer, mmap reader and current solver to dry-run claims. In the three
  matched-response runs at 278, 700 and 1300°/s, the generator scored two
  GREAT, five GOOD and two MISS. Its render-to-present p95 was 16.5–21.4 ms;
  the variable presentation delay makes these a stressed integration check.
  The latest game recording still uses an earlier digest and has no game
  verdicts for this build.
- Verification: 461 Python tests passed with one Win32-only skip. All four
  browser simulator tests passed, and the script index is current.

## Vulkan deadline before pixel conversion

- In the last recorded check, 6.529 ms of the 6.78 ms before CV submission
  elapsed between receipt of the raw Vulkan snapshot and handoff of its
  converted frame. The log cannot split conversion CPU from scheduler time.
- For an already valid prediction, Vulkan can defer conversion of a newer
  same-source snapshot in the final millisecond if the previous frame is
  still fresh at the deadline. Source changes and nonincreasing timestamps
  bypass deferral. The final dispatch gate still checks live identity and LMB.
- A temporary mmap and fake clock reproduce the recorded 6.529 ms delay.
  With the preceding runtime fix alone the claim is 5.87 ms late. With
  conversion deferred it reaches the existing deadline within 0.02 ms, and
  the next capture call reads the pending frame. A changed source blocks the
  old claim. These are virtual claims with simulated delay.
- The session comparator now exposes receive time, capture handoff duration,
  post-handoff CV submission delay and each earlier predicted deadline.
  Unrecorded or skipped frame rows no longer build diagnostic snapshots.
- Verification: 457 Python tests passed with one Win32-only skip. All four
  browser simulator tests passed, and the script index is current.

## Vulkan deadline before CV submission

- In `20261128_221648_746644` #1, frame 15987 arrived 0.67 ms before
  the existing center timer. Another 6.78 ms elapsed before CV submission.
  Space went out 13.23 ms after the old timer and the visual stop was 6.15°
  past center (CV_MISS). The recording uses an earlier build and contains
  no verified game result.
- On Vulkan, an already validated predicted timer receives the final
  millisecond before new-frame telemetry and CV submission. Source changes
  still cancel the plan first. Earlier frames retain concurrent CV and its
  completed-measurement priority. KEYDOWN keeps the frame used for the fit
  separate from the fresh frame verified at dispatch.
- With the recorded arrival and processing intervals applied to a fake clock,
  the same case changed from a fallback 12.25 ms after center to a predicted
  claim 0.01 ms after center. A source change at the same instant yields zero
  claims. The 18 focused timer cases passed.
- Audited early-motion seeding on 182 current and 663 older ordinary checks.
  No gain in virtual early claims on the current cohort, no recovery of the
  seven archived checks without input, and no material held-out improvement
  near the white center from a shorter speed window. Kept the existing fit.
- Verification: 454 Python tests passed with one Win32-only skip. All four
  browser simulator tests passed, and the script index is current.

## Space release and Vulkan reconnection

- Linux releases an overdue previous pulse before checking the next pulse's
  deadline. A delayed old callback cannot release the new pulse, and cleanup
  retries key-up if key-down was written before SYN failed. An overlap during
  the minimum hold logs INPUT_BUSY and consumes one attempt without stopping
  the session. Mocked input tests cover these paths.
- The Vulkan reader reconnects after the producer replaces the SHM file.
  Before remapping, the final dispatch check rejects the old file identity.
  A zeroed legacy header waits for fresh frames, and a stable invalid magic
  still reports an error. Mock SHM tests cover both restart forms and ensure
  sequence continuity. The older 24-check session closed with an SHM magic
  error, and this fix has yet to be exercised against a new live producer.
- Verification: 452 Python tests passed with one Win32-only skip. All four
  browser simulator tests passed, and the script index is current.

## Continuous mouse hold and stationary needle

- Linux evdev now preserves an input hold epoch across a release and
  re-press between runtime polls, including a dropped event packet. The
  runtime discards a CV result from the old hold and the final gate
  independently rejects its pending timer. Logs and replay keep that break.
  Windows retains its sampled focus and LMB checks.
- A single needle confirmed stationary from acquisition clears the blind
  fallback. This prevents another Space when reholding over a stopped ring.
  A moving check that stalls and a visible ring without a needle retain their
  existing fallback behavior. Both older behaviors were reproduced with fake
  input; the stationary repeat was absent from the 188 archived event logs.
- The last earlier-revision recording closed with 24 checks and 24 Space
  events. CV labeled 21 GREAT, 2 GOOD and 1 MISS. It contains no video or
  measured game verdict and uses the older source digest.
- The 7,666 recent and 8,059 historical forecast pairs matched the saved
  benchmark results exactly. Virtual claim counts matched on both cohorts.
- Verification: 444 Python tests passed with one Win32-only skip. All four
  browser simulator tests passed.

## Console backpressure and dispatch evidence

- Logged Linux runs send console events through a separate bounded writer.
  The engine and recorder continue if stdout blocks or closes. The manifest
  records written, dropped and pending console counts, and the CLI skips its
  console summary if that writer reports failure.
- Offline A/B/B/A with a full anonymous pipe: both baseline processes
  stalled for the 2 s test limit before any claim. Both candidates finished
  in 0.75–1.03 s with two claims each and a complete recording writer. A
  drainable pipe preserves event order and content. These were virtual
  claims with fake capture and no OS input.
- KEYDOWN now records the verified capture timestamp and sequence separately
  from the observation used by CV diagnostics. The comparator uses the
  explicit capture timestamp when present and labels its legacy fallback.
  For the new #23 sample from the previous running version, the checked
  frame was 16.36 ms old while the fit was 31.14 ms old. Its CV stop was
  0.092° past the measured white edge. The log contains no game verdict.
- Verification: 439 Python tests and all four browser simulator tests
  passed. One Python test requires Win32.

## Vulkan HUD scale

- The historical forced-1.25 recording `20260930_003427_726507` has four
  confident saved prompts centered at (160, 157) in a 320×240 frame. The
  full-ring guard needs 87.5 pixels vertically on each side. The native
  256×256 ROI retains more vertical pixels than the old Python canvas.
- `run-vulkan.py --ui-scale 1.25` now reads the complete 256×256 native ROI
  from SHM v3 without resizing or synthetic padding. The configured scale
  and offset reach the detector and the session manifest. Default 1.0
  keeps the original 320×240 solver frame. The flag sets the detector's
  expected scale and does not change the game's UI.
- With the archived layout recreated from the updated screenshot, the old
  240-row canvas reported RING_OUTSIDE_ROI. The full ROI recovered the white
  center and needle within 2° of the screenshot reference. A truly clipped
  ring still fails the full-ring guard. Old recordings lack the trimmed
  pixels, and no new live scaled-HUD verdicts were recorded.
- Verification: 434 Python tests passed, one requires Win32. All four
  browser simulator tests passed.

## Capture retry and prompt-loss profile

- A stuck Vulkan publication could preserve an expired prediction and make the
  runtime call capture with zero timeout indefinitely. The dispatch gate now
  expires it even when publication is unavailable. The runtime yields during
  a short retry and then waits for frames or expiry. LMB release disarms the
  timer even while the reader delivers no frames. Fake-clock regressions cover
  permanent failure, recovery after release and recovery while still held.
- In a 300 ms isolated A/B/B/A replay with a fake stuck capture, process CPU
  changed from 51.9–63.1% to 1.6–1.7%, and capture wait calls from
  32,265–33,618 to 224–248. All runs had zero claims.
- The live detector skips ring sampling when prompt confidence is below
  threshold. On 181 archived hinted frames without a prompt, CV CPU p95
  fell from 4.44 to 2.30 ms. All 57 accepted controls match exactly.
  Probe and video replay keep their diagnostic fields. In the historical
  forced-1.25 sequence, all four retained confident prompts had a clipped
  ring. Partial-ring validation remains open.
- The early-fit study kept the existing model. Least squares moved old
  fast p95 from 5.12° to 4.88° on 357 pairs and left recent p95 at ~1.65°.
  Requiring a 20 ms span lowered the old fast p95 to 4.30° while omitting
  96 fast pairs. On 144 archived Frenzy transitions, retaining only the last
  two prior points increased fast first-plan drift p95 from 4.37 to 8.07 ms,
  without increasing first-plan coverage. The current warm fit remains.
  See `reports/solver-frenzy-continuity-2026-11-28.json`.
- A read-only 12 s check of the active Vulkan buffer saw 90 fresh frames
  and no prompts. The active recorder still uses the previous revision,
  and it supplies no measured game grades.
- Verification: 428 Python tests passed and one Win32-only test was skipped.
  After adding the short-recovery control, all three retry cases passed.

## Follow-up

- The live recording still uses earlier Python and Vulkan revisions. All
  eight slices of the attachment match local event records exactly. The last
  session continued beyond the pasted log. Its additional stops are
  CV estimates, with no visible game verdicts in the recording.
- If CV has completed when a timer is serviced, the newest observation takes
  priority. A fake-clock Vulkan test covers ring disappearance at the old
  deadline and records zero claims. Per-frame telemetry separates when CV
  finished from when the runtime used it. Replay skips measurements discarded
  at session end.
- A failed mouse monitor stops ring confirmation. Linux evdev input overrun
  disarms the button state while the reader discards the incomplete packet
  and queries the kernel again.
- Two archived episodes had extra historical keydowns after a frozen needle
  hid part of the white arc while red scenery passed behind it.
  `20261122_110535_011800` #144→145 reproduced a second virtual attempt at
  +53 ms. `20261128_105617_977544` #4→5 reproduced a false new generation.
  A clipped white arc retains its prior target only with matching dark arc
  and one boundary-compatible candidate when multiple candidates are visible.
  Both false generations disappear on replay, and a true target shift still
  starts the next Frenzy check. Ambiguous stops remain ineligible for calibration.
- A replaced Vulkan swapchain cannot publish new pixels, even if one of its
  queued copies completes later. The layer calls replacement creation once
  because Vulkan retires the old handle even on failure. Mock failure and
  late-copy controls passed. Headless RADV replacement delivered all four
  expected frames with generations 1, 1, 2, 2 and matching pixels.
- The cached pre-input benchmark used seven finished attachment sessions.
  On 7,666 forecast pairs, visual error p95 was 0.97° with 22–42 ms horizons.
  Four pairs were at 800°/s or faster. 70 virtual claims preceded historical
  input and 107 were censored there. See
  `reports/solver-preclaim-benchmark-2026-11-28.json`.
- In five historical sessions, 1,519 forecast pairs at 800°/s or faster
  had p95 3.56°. Early fits had p95 5.12° (357 pairs) and established fits
  3.13° (1,162 pairs). The benchmark starts each check cold, while live
  Frenzy can retain motion. Tested shorter speed windows and phase smoothing.
  The best fixed smoothing improved the old fast p95 to 3.40°, with the
  worst early errors unchanged and a small effect on current recordings.
  Kept the measured-phase model.
- Rejected an alternate Portal wait because its timeout p95 was higher in
  both A/B pairs on this host. MinGW produced an x64 Windows worker; native
  DXGI behaviour still needs Windows.
- Follow-up verification: 425 Python tests passed, with one Win32-only skip.
  Four browser tests, four host Vulkan layer tests and the native contract
  passed. Two opt-in Flatpak tests were skipped to keep the running setup.

## First audit

- Matched the attached terminal trace to eight Vulkan recordings and audited
  188 current/old recording folders, including 11 without manifests. The
  attachment has 186 keydowns, 153 CV GREAT, 5 CV GOOD, 1 CV MISS, 26
  unconfirmed and one missing landing. The matched runs contain no measured
  game verdicts. The final folder was still being written during analysis.
- Four recent adjacent frame pairs started processing more than 12 ms before
  a predicted center and completed after it. The Vulkan runtime now services
  every pending predicted deadline alongside a single in-flight CV call.
  A fake-clock 23 ms CV regression reproduced a missed center and now
  dispatches within 0.3 ms of that center. Capture and LMB checks still gate it.
- Disarm stale or interrupted tracking, including obsolete fallback deadlines.
  A changed ring must be confirmed before its white center can arm a new
  attempt. Telemetry keeps the last frame of a check, CV wall/CPU timing and
  any skipped frames during interrupted recording.
- Detector benchmark uses 439 archived and updated-prompt inputs. Every
  measured field matches the prior revision. Hinted CV thread CPU p50 fell
  from 3.04 to 2.38 ms and p95 from 4.14 to 3.39 ms.
- Held-out motion forecasts show little gain from changing the fit or
  averaging the white arc. Faster incremental fit arithmetic preserves
  its output on 9,459 archived frames and lowers CPU p95 from 293 to
  160 µs. The response setting still needs an independent game-verdict
  comparison. Two late visual stops followed keydowns with under 0.5 ms
  local dispatch delay.
- Vulkan frees completed staging slots before SHM publication and reuses
  capture commands for matching images. Isolated headless RADV A/B/B/A
  source-age p95 was 22.85–26.97 ms before and 20.37–21.89 ms after.
  Verified delivered pixels, source continuity across producer restart and
  rejection of a second writer. Real Sober frame cost remains unmeasured.
- Use `tools/compare_solver_sessions.py <recording> --check-generation N`
  to inspect timing around a check. The candidate still needs matched visible
  GREAT/GOOD/MISS verdicts and live capture measurements with the updated
  layer. Neither the active game nor the running solver was interrupted.
- Validation: 410 Python tests passed and one Win32-only test skipped on Linux.
  The native contract and all four browser simulator tests passed.

## Earlier center-accuracy follow-up

- Follow-up `recordings/20261128_132532_012783` matches the solver with
  overlapping CV. #3 sent Space across a 94.95 ms present gap using
  46.05 ms old pixels. Vulkan now discards due predictions when the last
  capture is more than two recent frame periods old (minimum 40 ms).
  CV must re-establish motion before another plan.
- #16 lost its prompt and white arc before the scheduled center. The
  disappearance fallback sent Space with no ring visible. Full loss now
  clears both the prediction and fallback deadline. Brief loss can recover
  with fresh motion before the absence grace expires.
- #21 was sent 0.14 ms after the local deadline. The visual angle froze at
  176.71°, 0.71° before white. The last pre-key frame had the same angle.
  Refitting from that frame changes the continuous timer by less than
  0.1 ms. A prior-frame grid did not improve the p90 on held-out stops.
  No game-grade or input-tick evidence yet supports changing the aim or lead.

## Earlier 1 ms run

- Exact 1 ms run `recordings/20261128_125157_490543` had 11 keydowns, 8
  CV Greats and 3 unconfirmed, without measured game grades. Local dispatch
  median was 0.24 ms, max 0.52 ms. Live ROIs reached SHM about 0.11 ms after
  fence completion, consistent with the installed cached staging change.
- Rescoring restores #7 to CV GREAT at 82.30° (center 82.47°). Seven frames
  corroborate the stable angle. An unrelated red candidate in the fading
  frame can no longer erase it when the same dark arc and one matching
  needle are still visible. The ambiguous sample is ineligible. #8
  transitioned to another target and #9 lost the ring before a post-press
  angle was available.
- Vulkan now processes one fresh frame alongside an imminent predicted
  timer and applies a completed measurement before the old timer fires.
  Capture identity, LMB and the deadline still gate dispatch. A fake-clock
  runtime regression checks retiming and successful dispatch during slow
  CV. An offline counterfactual for #5 reduces measurement age from 27.7 to
  13.4 ms if CV completes in the measured local median. Live accuracy still
  needs the updated solver and visible game verdicts.

## Earlier task — Live Sober stutter, 2026-11-27

- Nov 28 after reboot on `7.3.6-1-cachyos`, user reports shorter stutters and
  no long Alt+Tab stall. At startup there was 5.8 GiB available RAM, almost no
  swap and no framebuffer errors. New brightness layer confirmed by mapped
  inode. Sober, Firefox video and StreamDesk H.264 stream were running together.
- Focused 45 s sample had 56.6 presents/s, 87 intervals ≥50 ms and two ≥100 ms.
  Drops into 21–29 presents/s coincided with 37–77% host CPU pressure in
  one-second samples. No AMD errors during that observation. Firefox pause
  improved a short bad window (53.3→85.1 presents/s; ≥50 ms gaps 21/9 s→12/12 s),
  but a separate on→paused→on probe had no ≥100 ms gaps in any phase. Playback
  restored and stream stayed active. This establishes current load sensitivity,
  not a single root cause or the cause of the regression. Firefox, KWin and the
  kernel were updated Nov 25. The existing Ryzen boost restriction is unchanged.
- Repeat at 11:11–11:13 with the game near 60 presents/s between dips: all
  eight CPU policies fell to 399 MHz and presentation fell to about 20–39/s.
  In a 32 s read-only SMU sample, 21 of 78 polls were under 600 MHz. AC stayed
  online and sampled CPU temperature was below the 70 °C RyzenAdj target.
  User confirmed the battery is physically disconnected and throttling also
  happened with it installed. Exact firmware trigger remains unknown.
  Brightness contrast comparison lost focus before the config was touched.
- Stock RyzenAdj daemon reapplies 16/18/16 W and 70 °C every 2 s. SMU rejects
  its original `stapm-time=65535`. Tested lower limits (12/14/12 W, 60 °C)
  in the focused game with Firefox and StreamDesk active. Across A1/B/A2
  (22/60/45 s), presentation averaged 58.9/59.3/59.9 per second and no CPU
  sample was below 600 MHz. B peak CPU temperature was 56.4 °C vs 58.3 °C
  in both A samples. The earlier 399 MHz stall was absent in all three runs.
  Installed `/run/systemd/system/ryzenadj-daemon.service.d/70-vd-cooling-test.conf`
  to reapply the test settings until the next reboot. Original unit and script
  are intact. Live limits and service state were verified after restart.
  A later 34 s focused sample with the override had 54.9 presents/s, four
  gaps ≥100 ms and zero low-clock samples. The SMU briefly reported
  15/30/25 W within that sample, then all 24 follow-up reads held 12/14/12 W.
  The lighter profile remains a trial. The remaining frame gaps are unassigned.
- At 11:25, a new 31 s in-focus sample held 12/14/12 W and 60 °C throughout.
  It had 56.3 presents/s, three gaps ≥100 ms and zero low-clock samples out
  of 92. The remaining stutter reproduced without the 399 MHz drop. A live
  contrast A/B/A (18/26/19 s) had 59.5/56.1/54.0 presents/s and 1/0/4 gaps
  ≥100 ms. Browser playback state changed during observation and the sample
  does not establish a contrast improvement. Restored `detail=0.6`.
- At 11:31:44.686–11:31:49.269 the same live swapchain recorded a 4.560 s
  interval between present calls. KDE recorded loss of focus at 11:31:52,
  after frames had resumed. No nearby AMD framebuffer/reset or OOM messages.
  The RyzenAdj override was active. No simultaneous CPU clock or thread
  measurements exist for that past gap. A 135 s follow-up instrumenting
  stale captured frames and Sober/KWin waits had no trigger above 450 ms.
  Code and live settings were kept as they were for this diagnosis.
- More long gaps at 11:38:04 and 11:38:49, in 2.49 s and 3.35 s windows
  with just three presents each. The 11:38:54 focus switch followed the latter
  gap. The periodic Sober session log heartbeat also occurs without stalls.
  No matching kernel AMD/reset/OOM or StreamDesk event. Targeted wait probe
  found no trigger over 220 s; output `/tmp/vd-freeze-capture.7oerqx/probe.log`.
- A 63.2 s live pause of capture and brightness ended at 11:44:45 and had three
  gaps ≥100 ms, one ≥255 ms. Focus changed in that window, so the result does
  not establish a cause. Verified original brightness and fresh solver frames
  after restoring both. User explicitly directed that further freeze diagnosis
  leave the solver alone.
- Firefox CPU quota test at 11:51 (video and StreamDesk active, Sober focused):
  A1/B/A2 at 21/31/21 s gave 58.7/59.7/59.9 presents/s and 2/2/0 gaps ≥50 ms.
  No low-clock samples or gaps ≥100 ms occurred in any phase. The quota had
  191 throttled periods, with no repeatable benefit. Restored Firefox quota.
  The solver and lighting were left active.
- User clarified that the picture can judder on the laptop screen despite
  the FPS counter. The scoped Sober window opacity test was reverted to 1.0
  at 11:55:53 after a 24 s KMS trace showed about 43 page-flip completions/s
  and 50 ms p95 spacing with opacity 0.999. Focus changes limit this test.
  At 11:56:12 the wait probe caught a 3.2 s frame gap with normal CPU clocks,
  around 230 MiB host swap-ins and no matching kernel error. One other gap
  sampled a DRM sync-object wait in a Sober thread. These observations do
  not locate the cause of every gap. Solver capture stayed active.
- At 11:59 Firefox closed independently. With the game in focus, a temporary
  1.5 GiB Sober `memory.low` test (18/38/18 s) got 59.7/59.8/59.6 presents/s,
  1/1/2 intervals ≥50 ms, and no intervals ≥100 ms. Host swap-ins fell across
  all phases. No reproducible gain. Restored all original cgroup values.
- At 12:03 the focused game remained at opacity 1.0. The 25 s DRM trace
  mapped eDP-1 to CRTC 0 and measured 58.50 flip completions/s (median 16.66
  ms, p95 16.68 ms, longest 199.94 ms). Nearby Sober telemetry averaged
  59.49 present calls/s with one interval ≥100 ms. Capture stayed active.
- A 48 s follow-up held focus, averaged 59.16 eDP flip completions/s, and had
  five gaps ≥50 ms, the longest 150 ms. During that gap Sober recorded two
  intervals in the 50–99 ms range in the neighboring one-second buckets.
  CPU stayed above 1.32 GHz and the host read one 4 KiB swap page across
  the samples bracketing the gap. Four other ≥50 ms display gaps had no
  matching ≥50 ms app interval in the available one-second buckets.
- At 12:07 a 47 s eDP trace again caught two gaps ≥100 ms (133 and 217 ms)
  while Sober stayed in focus. Both aligned with ≥100 ms in Sober's
  one-second present buckets. Shorter gaps still had no such clear match.
  The attempted KWin ioctl trace returned no matching events, so the trace
  cannot separate KDE submission from driver completion. No further runtime
  setting changes. Raw timing: `/tmp/vd-commit.ytb1cvl1/events.json`.
- User reported renewed freezes around 12:09. Telemetry stopped showing
  presents for several seconds before the logged focus switch at 12:09:25.
  A later focused AMD GPU floor test (15/32/17 s) compared `auto`, manual
  600–1600 MHz, and `auto` again. Results were 59.86/57.23/58.78 presents/s,
  with 0/4/1 intervals ≥100 ms. Peak CPU temperature stayed below 59 °C.
  AMD auto mode and stock 200–1600 MHz limits restored and read back.
- CPU `performance` governor trial (16/35/19 s) kept the 2 GHz ceiling and
  boost disabled. Results were 55.76/55.24/50.95 presents/s and 2/7/4 gaps
  ≥100 ms. Focus switched during the comparison and Firefox reopened, so
  no comparable improvement was demonstrated. Restored `schedutil`.
  Shortly after Firefox reopened, `vmstat` recorded up to 48,224 KiB/s of
  swap-out with `vmstat`'s default units (about 47 MiB/s); the rate is from
  the startup interval, and Sober was out of focus for some of it.
- With Firefox playing video and StreamDesk active, focused RyzenAdj A/B/A
  (16/36/18 s) compared 12/14/12 W, 13/15/13 W, and 12/14/12 W at 60 °C.
  Results: 57.52/58.83/59.96 presents/s, 2/5/0 gaps ≥50 ms and 0/1/0 ≥100 ms.
  The increased limits gave no repeatable benefit. Restored and read back
  12/14/12 W, 60 °C and thawed the existing daemon. Sober stayed running.
  A 41 s post-restore sample averaged 58.87 presents/s, seven gaps ≥50 ms
  and none ≥100 ms. StreamDesk stayed active. Firefox playback changed to
  paused independently, limiting comparisons with earlier playback samples.
- Root-cause evidence at 12:28–12:32: during a 52 s BPF allocation sample,
  KWin retained 66,208 KiB of newly tracked ≥16 KiB allocations while host
  `SUnreclaim` grew 77,640 KiB. Kernel heap histograms tied the three dominant
  matching allocation groups to `udmabuf_create`. A DMA-BUF census found
  105,697 live `udmabuf` objects and KWin held ~105,831 AMD GEM objects, far
  more than its open dma-buf descriptors. The sum of exported object sizes
  overlaps pinned pages and is not physical RAM use.
- Focused A/B/A (24/55/24 s) gated new udmabuf exports via the kernel size
  limit. Per-phase `udmabuf_create` allocation triplets were 655/0/703 and
  unreclaimable slab grew 34.2/1.5/33.7 MiB. Gaps ≥50 ms were 11/3/7 and
  gaps ≥100 ms were 7/0/0; the old buffer pool remained live in all phases.
  Affected new allocations and slab growth stopped. Sober and StreamDesk
  stayed up. `report.json` is in `/tmp/vd-udmabuf-limit.4rh9uop7/`.
- Applied the reversible boot and live workaround through
  `/etc/tmpfiles.d/90-kwin-udmabuf-workaround.conf` (`size_limit_mb=0`). This
  is a host-wide gate on new udmabuf exports. To roll back, remove this rule
  and restore the live value `2147483647`. Previously retained buffers need
  a fresh graphical session or reboot to release. Do not interrupt the live
  game to do that without confirmation. Post-reboot memory and in-game
  cadence are still unverified.
- Two post-apply kernel censuses 50 s apart: 106,795 → 106,793 udmabufs and
  6,082,404 → 6,082,416 KiB unreclaimable slab. Of these, 106,142 buffers
  have exactly the page-rounded size of a 1440×1080 32-bit StreamDesk frame
  (6,221,824 B). The existing stream continued. With the retained pool still
  present, available RAM fell to 351,248 KiB and the running game still showed
  frame gaps ≥255 ms, so the live growth fix alone did not clear the symptoms.
  The reboot question received a request for explanation, not authorization.
- At 12:35, still on the same boot and KWin PID, the enabled workaround held
  unreclaimable slab near 6,082,400 KiB. With about 544 MiB RAM available, a
  93 s focused Sober sample averaged 55.4 presents/s and still had eight
  intervals ≥100 ms, including three ≥255 ms. Capture and StreamDesk were
  active. Confirmed the boot rule runs before sysinit. A clean boot and
  comparable play sample are needed to verify freeze recovery.

- While Sober and the solver were running, the host was swapping and `amdgpu`
  logged framebuffer pin failures (`-ENOMEM`). Kernel `SUnreclaim` was about
  6 GiB. Its allocation owner is unverified.
- Changed the installed `vd_bright.conf` from `auto` to `off`. The live layer
  confirmed `Brightness OFF` and capture stayed active. Both processes kept
  running. The original config is `/tmp/vd-bright-before-freezes-3h9b_kti.conf`.
- In `recordings/20261127_202523_279798/events.jsonl`, comparable 32 s windows
  had 42.3 presents/s and seven ≥100 ms gaps before, versus 59.3 and one after.
  The following 32 s had 50.7 presents/s and four such gaps. No new framebuffer
  pin failures during that observation.
- Follow-up in the same process and swapchain: 154 s with Sober in focus,
  59.93 presents/s and zero gaps ≥100 ms. Several earlier long gaps coincided
  with focus changes. No new AMD framebuffer errors. Kernel slab usage was
  still about 6 GiB and identifying its owner requires privileged diagnostics.
- Later Alt+Tab stalls occurred with brightness off. Stopping the KDE
  foreground booster and clearing its CPU/VRAM boosts did not resolve them.
  An AMD framebuffer `-ENOMEM` recurred at 20:54:44 with low present cadence.
  Set only the running fullscreen Sober window opacity to `0.999` at 20:55:55
  to bypass direct scanout. Observed additional focus changes and some short
  stalls, but no new framebuffer errors or multi-second gaps in that sample.
  The foreground booster remains stopped for this KDE session. The opacity
  adjustment lasts for this window.
- The brightness layer now bypasses an unfinished frame fence, reuses recorded
  commands until tone settings change, keeps its shared image on one queue
  and skips contrast samples at `detail=0`. Same-setting headless RADV output
  matched all 320×320 pixels, and capture retained the original ROI. Hook
  medians were 133–156 µs before and 93–95 µs after on this fixture. Full suite:
  376 passed, 1 skipped. The new library is installed for the next Sober launch.
  Restored the original `mode=auto` settings in the running game at 20:57:52.
  With the already loaded library and scanout bypass, the first 64 s had
  59.41 presents/s and three gaps ≥100 ms. A focused 38 s interval was at
  59.98 presents/s with zero such gaps and capture active.
- After relaunch, the live layer inode matched the installed update and
  brightness was active. The window had returned to opacity `1.0`. Presents
  stopped for almost 7 s and `amdgpu` reported framebuffer `-ENOMEM` after
  that stall. KWin/Plasma D-Bus pings continued to answer. Kernel slab remained
  about 6 GiB and memory pressure rose during the stall.
- Recorded two user keyboard layout changes at 21:45:51 and 21:45:53 alongside
  the KDE keyboard popup and nearby frame gaps. Restored the Sober-only
  opacity `0.999` at 21:46:00 and disabled the KDE layout popup with
  `plasmarc [OSD] kbdLayoutChangedEnabled=false`. Two controlled layout changes
  at 21:47:09 produced no popup and a max 15 ms present bucket in the 4 s test
  window. Other frame gaps remained. No new framebuffer errors in this sample.
  Evidence: `/tmp/vd-desktop-stutter.Vsb3PS/events.log`. No process restarted.
- At 22:01:57–22:01:58, AMD logged ten new framebuffer `-ENOMEM` errors.
  The same Sober window still had opacity `0.999`. `SUnreclaim` was about
  6 GiB with under 1 GiB `MemAvailable`. A boot into the already installed
  `6.18.65-1-cachyos-lts` is an available comparison with `7.3.6-1-cachyos`.
  No reboot performed.

## Earlier task — Vulkan center accuracy, 2026-11-27

- The matched live log is `recordings/20261127_180204_830308`. Attempts 1–32
  aimed at the white center. Visual grades were 27 GREAT, 1 GOOD, 3 MISS and
  1 unconfirmed. None of the grades was verified in the game UI. All three
  CV misses settled near the last angle before Space. In #21 two consecutive
  presents were 33.1 ms apart. The fast #13 white window lasted about 12 ms.
- Audited 172 recording directories including 11 without manifests. The
  40,204 steady-motion forecasts had 1.12° p95 error at 12–52 ms. Across 497
  scored stops, using the preceding frame as the response model fit worse
  than the existing continuous prediction. Keep the geometric center and the
  provisional 4 ms game response.
- Vulkan dispatch now centers on the median of up to four recent local delays,
  carries the observed tail as uncertainty and drops expired compensation
  before a new check. The 731-sample timing comparison reduced median local
  error from 0.485 to 0.272 ms and p95 from 4.761 to 3.691 ms, with p99 growing
  from 8.613 to 9.758 ms. Linux also checks the deadline inside the uinput
  lock immediately before issuing keydown.
- The Vulkan layer prefers compatible cached/coherent staging memory. In an
  original→new→new→original headless RADV run, all 183 captured frames passed
  the color check. Fence-ready to SHM median was 4.28–6.32 ms before and
  0.09–0.12 ms after. The local build is ready. Installed Sober and physical
  input were untouched. The session comparator now includes Vulkan dispatch
  stages. The remaining check is a new recording with the updated layer and
  visible game verdicts, compared by generation.

## Earlier task — Windows solver, 2026-11-26

- Last available tester run reports 24.8 ms median and 69.4 ms p95 frame
  delivery gaps, 65.5 ms active CV wall p95 and 117.7 ms active source-age
  p95. The report named beta.5 lacks beta.5-specific timing fields, so its
  exact revision is unverified. Neither old logs nor local CV imply live grades.
- On 221 archived Windows ROI images, acquisition CPU p95 fell from 3.22 to
  2.49 ms on Linux using a centered Windows prompt search before full search.
  All 55 accepted centers, arcs and needle measurements matched. Correlation
  scores can change slightly due to cropped versus full OpenCV matching.
  Historical replay attribution put engine and planner CPU work below 0.08 ms
  p95. [fast-anything](https://github.com/EL4CTEO/fast-anything) and
  [rust-anything](https://github.com/erkamyaman/rust-anything) were reviewed.
  Rust replacement of the planner has little headroom at the measured cost.
- Windows runs one CV call in parallel with an outstanding GREAT timer.
  Capture waits use high-resolution sleeps near a deadline. During initial
  geometry confirmation, unambiguous needles in two fresh frames can establish
  motion. The final source/freshness/focus/LMB checks remain in the dispatch
  path. The default game response stays provisional at 4 ms.
- The DXGI worker reports present, acquire and copy timestamps and accumulated
  frames. Manifests also report pipe and publication delays, CV wall/thread
  CPU, dispatch wake lag, final key gate and SendInput. Scheduled errors are
  model estimates. Actual center accuracy still needs the Windows tester.
- Beta 7 rechecks freshness and the press deadline after the final Win32
  window and mouse validation. A simulated 15 ms stall at that gate now
  records one skipped attempt and produces no keydown. An older Windows log
  placed one delay at 8.25 ms before the Win32 request and a separate sample
  at 10.47 ms inside SendInput. The simulated case does not identify the
  cause of any actual grade.
- Windows PowerShell downloaded and verified public beta.7 on a clean runner
  (run 45829094905). A single-run report from `tools/compare_solver_sessions.py`
  reads DXGI capture stages, signed modeled offsets and deadline misses. Live
  acceptance still requires visible grades and the matching logs from beta.7.

## Earlier task — updated prompt, 2026-10-24

Request: adapt the external solver to the updated skill-check appearance in the
user's screenshot; investigate whether the arrow obscures the target.

## Findings and decisions

- Reproduced on the original screenshot: the old detector returns NO_PROMPT
  (score 0.134). With the ring center supplied manually it already measures the
  white zone (~153–164 degrees), dark zone and new red arrow (~152 degrees).
- Added the new jagged Space prompt alongside the legacy icon. Kept the .80
  acceptance threshold, ring/needle measurements, timing, dispatch checks and
  GREAT-only targeting. Custom `Detector(template=...)` remains exclusive.
- New template: grayscale crop x=87..156, y=89..123 from the screenshot, with
  its 70x35 canvas centered on the ring at (122, 106.5), not on the glyph box.
- Existing `retained_target` handles tested new-arrow occlusion; no speculative
  geometry or timing changes. Response remains 4 ms, provisional; dispatch-delay
  learning stays separate. No game restart or physical input was performed.

## Changed files

- `vd/vision.py`: match either default prompt in local/full searches.
- `assets/space_template_20261024.png`: new prompt template.
- `tests/fixtures/skillcheck_20261024.png`: screenshot crop with original pixels and display metadata removed.
- `tests/test_updated_skillcheck.py`: screenshot, ROI/scale, compression,
  absent-prompt, occlusion/relocation and fake-motion GREAT regressions.
- PROJECT_MAP, CURRENT_TASK and metadata-only SCRIPT_INDEX refreshed.
- Preserve all pre-existing dirty files and recordings; the starting checkout
  already contained substantial uncommitted timing/capture work.

## Validation and remaining work

- Before the fix, seven new screenshot/ROI/engine cases failed with NO_PROMPT;
  the absent-prompt negative control passed.
- After the fix, all 13 new checks pass; full Python suite: **295 passed in
  49.66 s**. The original screenshot now returns OK with score ~1.0.
- Before/after comparison: 480 sampled frames from two legacy videos, 151
  accepted prompts (150 with a visible white target), no visibility or accepted
  measurement differences. Recent sessions have no video to validate the update.
- Offline detector timing: new prompt with center hint median 2.76 ms, p95
  3.61 ms; legacy hinted median 2.72 ms vs 2.70 ms before. Host-only timings,
  not a capture/FPS or input-latency measurement. Report:
  `reports/skillcheck-update-2026-10-24.json`.
- Live GREAT/GOOD/MISS results for the updated game remain unmeasured. Restart
  only the solver to load the change; do not automatically restart Sober.
- Prior timing evidence: `reports/rare-miss-audit-2026-10-19.json` and related
  reports. CV labels and synthetic claims are not authoritative game verdicts.

## 2026-11-14 — Sober 1.8.0 + brightness

- Sober 1.8.0 (GNOME 51 → VulkanLayer 26.08): installed capture layer v3 loads,
  `capture=YES`; swapchain now sometimes VK_FORMAT_R8G8B8A8 (37), already handled
  and tested. Installed `.so` == current build. No solver-side break found.
- Join failures after the update are `TlsVerificationFail` (network/route, not this
  repo): one 1.8.0 session joined and ran 24 min. Not fixed here.
- Brightness (user: VD only, no cheats): Roblox FFlag allowlist rejects lighting flags,
  so the effect is a screen post-process inside our capture layer (vkBasalt attempt
  dropped). `VD_BRIGHT_ENABLE=1` (set by `start-vulkan-sober.sh`, `VD_BRIGHT=0` off)
  arms it; a watcher thread reads `$XDG_DATA_HOME/sober/sober_logs/latest.log`
  (`GameJoinLoadTime ... universeid:N` on, `setStage: (stage:LuaApp)` off) and
  `vulkan/vd_bright.conf` (mode auto/on/off, strength, lift, detail, universes;
  live, 0.5 s). VD = universe 6739698191 (place 93978595733734); 10774406718 is a
  different game. Chain: app waits -> capture copy -> effect (copy + fullscreen
  shader `shaders/bright.*`, embedded `bright_spv.h`) -> present, so the solver
  reads original pixels. UNORM 8/10-bit swapchains only; any failure fails open.
- Checks: native contract covers chain order, effect off, no-consumer, submit
  failure, teardown, config/log parsing. vkcube (RADV) runs the effect on formats
  44/64 without errors; FPS cost not measured (hidden window throttled).
- After checker: effect requires a graphics present family, resets on log
  truncation, keeps last settings if the config reads empty, no longer counts as a
  capture drop. Left: shared intermediate image is unordered if presents alternate
  between two queues of one family (not seen in Sober).
- Unverified: capture -> effect semaphore chain on a real GPU (vkcube gives format
  64 = no capture under Wayland; XWayland run presented 0 frames). Only one short
  VD session in Sober logs, so lobby -> match teleport behaviour of the LuaApp
  "off" rule is unknown (a new VD join line turns it back on).
- Not verified live: no Sober run with the effect, no recording, no GREAT/GOOD/MISS
  data on 1.8.0. Python suite: 296 passed.
