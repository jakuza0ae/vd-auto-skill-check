import threading
import time
import json
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from vd import input as vd_input
from vd.capture import Frame, default_roi
from vd.runtime import replay, run_session
from vd.dispatch import dispatch
from vd.engine import Engine
from vd.input_state import InputPulseBusy
from vd.motion import Motion
from vd.vision import Arc, Measurement, Needle


class FakeProcess:
    @staticmethod
    def poll():
        return None


class FakeCapture:
    def __init__(self, *, synthetic, fps, priority=5, source='monitor',
                 normalize_window_scale=False):
        assert synthetic is False
        assert source in ('monitor', 'window', 'region')
        self.priority = priority
        self.roi = default_roi(source)
        self.cv = threading.Condition()
        self.proc = FakeProcess()
        self.stopping = False
        self.error = None
        self.latest = None
        self.sequence = -1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stopping = True

    def next(self, after=-1, timeout=1.0):
        time.sleep(.005)
        self.sequence = after + 1
        now = time.monotonic()
        frame = Frame(self.sequence, np.zeros((self.roi[3], self.roi[2], 3), dtype=np.uint8), now,
                      now, now, 'test_clock', False, None, 'test_caps',
                      source_size=(1920,1080))
        with self.cv:
            self.latest = frame
        return frame


class FakeMouse:
    def __init__(self):
        self.lock = threading.RLock()
        self.state = vd_input.MouseState(False, True, 'fake_mouse', None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def snapshot(self):
        return self.state


class FakeOutput:
    error = None

    def __init__(self):
        self.pulses = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def pulse(self):
        self.pulses += 1
        raise AssertionError('Blank test frames must never schedule physical input')


def test_run_mode_initializes_capture_mouse_and_output_without_physical_presses(monkeypatch, tmp_path):
    output = FakeOutput()
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr(vd_input, 'MouseMonitor', FakeMouse)
    monkeypatch.setattr(vd_input, 'SpaceOutput', lambda: output)

    result = run_session(seconds=.06, synthetic=False, fps=60, directory=tmp_path / 'run',
                         lead_seconds=.06, lead_uncertainty=.015, physical=True)

    assert result['mode'] == 'run'
    assert result['frames'] > 0
    assert result['physical_presses'] == 0
    assert output.pulses == 0
    assert result['performance']['frame_processing_ms']['p50'] > 0
    assert result['performance']['frame_processing_ms']['p95'] >= result['performance']['frame_processing_ms']['p50']
    assert result['performance']['frame_age_ms']['p50'] >= 0
    assert result['performance']['capture_pipe_age_ms']['samples'] > 0
    assert result['performance']['frame_delivery_gap_ms']['samples'] == result['frames'] - 1
    assert result['performance']['frame_delivery_gap_ms']['p95'] > 0
    assert 0 <= result['performance']['main_cpu_percent']
    assert result['performance']['elapsed_seconds'] > 0


def test_unhealthy_mouse_does_not_keep_confirming_rings(monkeypatch, tmp_path):
    class BrokenMouse(FakeMouse):
        def __init__(self):
            super().__init__()
            self.state = vd_input.MouseState(True, False, 'fake_mouse', 'device lost')

    class NeverMeasure:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, *_args, **_kwargs):
            pytest.fail('Unhealthy mouse must disarm before measuring')

    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr('vd.runtime.Detector', NeverMeasure)
    monkeypatch.setattr(vd_input, 'MouseMonitor', BrokenMouse)
    monkeypatch.setattr(vd_input, 'SpaceOutput', FakeOutput)
    result = run_session(seconds=.05, synthetic=False, fps=60,
                         directory=tmp_path/'lost-mouse', lead_seconds=0,
                         lead_uncertainty=0, physical=True, recording=False)
    assert result['frames'] > 0
    assert result['claims'] == 0
    assert result['reasons'] == {'MOUSE_UNAVAILABLE': result['frames']}


def test_runtime_passes_selected_capture_source_to_portal(monkeypatch, tmp_path):
    selected=[]

    class SourceCapture(FakeCapture):
        def __init__(self, *, synthetic, fps, priority=5, source='monitor',
                     normalize_window_scale=False):
            selected.append((source, normalize_window_scale))
            super().__init__(synthetic=synthetic,fps=fps,priority=priority,source=source)

    monkeypatch.setattr('vd.runtime.PortalCapture', SourceCapture)
    run_session(seconds=.025,synthetic=False,fps=60,directory=tmp_path/'window-source',
                lead_seconds=.035,lead_uncertainty=.020,recording=False,
                capture_source='window', normalize_window_scale=True)

    assert selected==[('window', True)]


def test_runtime_reports_capture_worker_cpu_share(monkeypatch, tmp_path):
    class CpuCapture:
        def __init__(self, **_):
            self.cv = threading.Condition()
            self.proc = FakeProcess()
            self.stopping = False
            self.error = None
            self.latest = None
            self.cpu_time_ns = 0
            self.last_received = None

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.stopping = True

        def next(self, after=-1, timeout=1.0):
            time.sleep(.005)
            received = time.monotonic()
            if self.last_received is not None:
                self.cpu_time_ns += int((received - self.last_received) * 500_000_000)
            self.last_received = received
            self.latest = SimpleNamespace(sequence=after + 1,
                image=np.zeros((240, 320, 3), dtype=np.uint8),
                media_time=received, received_time=received, consumed_time=received,
                timestamp_kind='test_clock', synthetic=False, pts_ns=None,
                    negotiated_caps='test_caps',worker_cpu_time_ns=self.cpu_time_ns)
            return self.latest

    class BlankDetector:
        def __init__(self, *, roi_offset=(0, 0), ui_scale=1.0, require_prompt=False):
            self.roi_offset=roi_offset
            self.ui_scale=ui_scale

        def measure(self, image, timestamp, *, center_hint=None):
            return Measurement(timestamp,None,0,None,None,(),'NO_PROMPT')

    monkeypatch.setattr('vd.runtime.PortalCapture', CpuCapture)
    monkeypatch.setattr('vd.runtime.Detector', BlankDetector)
    result=run_session(seconds=.05,synthetic=False,fps=60,directory=tmp_path/'cpu',
                       lead_seconds=.035,lead_uncertainty=.020,recording=False,
                       video_recording=False)

    cpu=result['performance']['capture_worker_cpu_percent']
    assert cpu['samples']==result['frames']-1
    assert 48<=cpu['p50']<=52
    assert result['performance']['lifetime_max']['capture_worker_cpu_percent']>=cpu['max']


@pytest.mark.parametrize(('speed', 'fps', 'rendered', 'drop_arc'), (
    (700, 60, False, False), (1300, 60, False, False), (700, 30, False, False),
    (1300, 30, False, False), (700, 60, True, False), (1100, 30, True, False),
    (1300, 30, True, False), (1800, 30, True, False), (700, 60, True, True),
))
def test_runtime_timer_dispatch_hits_great_between_capture_frames(
        monkeypatch, tmp_path, speed, fps, rendered, drop_arc):
    from test_vision_solver_bench import bench_frame

    clock = SimpleNamespace(now=1.0)
    response=.004 if rendered else 0.
    stressed=rendered and speed in (1100,1800)
    initial_angle=325 if speed==1100 else 270
    targets=(40,) if stressed or not rendered or drop_arc else (40,190)
    delivery_jitter=(.006,.012,.018) if stressed else (.002,.003,.004)

    def monotonic():
        clock.now += .000001
        return clock.now

    def sleep(seconds):
        clock.now += max(0, seconds)

    monkeypatch.setattr('vd.runtime.time', SimpleNamespace(monotonic=monotonic,
        perf_counter=monotonic, process_time=lambda: 0., sleep=sleep))

    class TimerCapture:
        def __init__(self, *, synthetic, fps, priority=5, source='monitor',
                     normalize_window_scale=False):
            assert synthetic is False
            assert source in ('monitor', 'window')
            self.fps = fps
            self.origin = monotonic() + .002
            self.next_at = self.origin
            self.sequence = 0
            self.cv = threading.Condition()
            self.proc = FakeProcess()
            self.stopping = False
            self.error = None
            self.latest = None

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.stopping = True

        @property
        def next_delivery_at(self):
            return self.next_at + (delivery_jitter[self.sequence%3] if rendered else 0.)

        def next(self, after=-1, timeout=1.0):
            deadline = monotonic() + timeout
            delivery = self.next_delivery_at
            target = min(delivery, deadline)
            sleep(target - monotonic())
            received = monotonic()
            if delivery > deadline:
                return None
            media = self.next_at
            self.next_at += 1 / self.fps
            image = np.zeros((240, 320, 3), dtype=np.uint8)
            hits = sum(at+response<=media for at in output.keydowns)
            if rendered and hits<len(targets):
                angle=(initial_angle+speed*(media-self.origin))%360
                image=bench_frame((160,162.5),angle,targets[hits])
                if drop_arc and self.sequence==10:
                    y,x=np.ogrid[:240,:320]
                    radius_squared=(x-160)**2+(y-162.5)**2
                    angular_position=np.degrees(np.arctan2(y-162.5,x-160))%360
                    arc_pixels=((59**2<radius_squared)&(radius_squared<74**2)
                                &(35<angular_position)&(angular_position<55)
                                &(image.min(axis=2)>140))
                    image[arc_pixels]=(18,21,25)
            frame = Frame(self.sequence, image, media, received, received,
                          'vulkan_monotonic' if rendered else 'test_clock', False, None,
                          'test_caps',source_epoch=(7,1),source_generation=1)
            self.sequence += 1
            with self.cv:
                self.latest = frame
            return frame

    class HeldMouse(FakeMouse):
        def __init__(self):
            self.lock = threading.RLock()
            self.state = vd_input.MouseState(True, True, 'fake_mouse', None)

    class RecordingOutput:
        error = None

        def __init__(self):
            self.keydowns = []
            self.dispatch_windows = []

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def pulse(self):
            at = monotonic()
            phase = (initial_angle + speed * (at + response - capture.origin)) % 360
            assert len(self.keydowns)<len(targets)
            assert Arc(targets[len(self.keydowns)],10).contains(phase)
            self.keydowns.append(at)
            self.dispatch_windows.append((capture.latest.received_time, at, capture.next_delivery_at))
            return vd_input.Keydown(at, at)

    capture = None
    output = RecordingOutput()

    def create_capture(**kwargs):
        nonlocal capture
        capture = TimerCapture(**kwargs)
        return capture

    class SpinnerDetector:
        def __init__(self, *, roi_offset=(0, 0), ui_scale=1.0, require_prompt=False):
            self.roi_offset=roi_offset
            self.ui_scale=ui_scale

        def measure(self, image, timestamp, *, center_hint=None):
            angle = (initial_angle + speed * (timestamp - capture.origin)) % 360
            return Measurement(timestamp, (160, 162.5), .99, Arc(40, 10),
                               Arc(51, 42),
                               (Needle(angle, 100, 1, 50, 2),), 'OK')

    class InlineWorker:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def submit(self, work, *args):
            future = Future()
            future.set_result(work(*args))
            return future

    options={}
    if rendered:
        monkeypatch.setattr('vd.runtime.ThreadPoolExecutor', InlineWorker)
        options=dict(capture_source='vulkan',capture_factory=lambda:create_capture(synthetic=False,fps=fps))
    else:
        monkeypatch.setattr('vd.runtime.PortalCapture', create_capture)
        monkeypatch.setattr('vd.runtime.Detector', SpinnerDetector)
    monkeypatch.setattr(vd_input, 'MouseMonitor', HeldMouse)
    monkeypatch.setattr(vd_input, 'SpaceOutput', lambda: output)
    result = run_session(seconds=.48 if rendered else .35, synthetic=False, fps=fps,
                         directory=tmp_path / f'timer-{speed}-{fps}',
                         lead_seconds=response, lead_uncertainty=.020,
                         physical=True, learn_lead=False, recording=False,
                         video_recording=False, **options)

    assert result['physical_presses'] == len(output.keydowns) == len(targets)
    if drop_arc:
        assert result['measurement_reasons']['NO_TARGET']==1
    for previous_frame_at, keydown_at, next_frame_at in output.dispatch_windows:
        assert previous_frame_at < keydown_at < next_frame_at


def test_no_recording_skips_video_writer_and_still_reports_performance(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr('vd.runtime.Engine.snapshot',
                        lambda _: pytest.fail('An unrecorded frame needs no snapshot'))

    result = run_session(seconds=.03, synthetic=False, fps=60, directory=tmp_path / 'unused',
                         lead_seconds=.06, lead_uncertainty=.015, recording=False)

    assert result['recording'] is None
    assert not (tmp_path / 'unused').exists()
    diagnostic = json.loads(capsys.readouterr().out.strip())
    assert diagnostic['kind'] == 'PERFORMANCE'
    assert diagnostic['frame_processing_ms']['samples'] > 0
    assert diagnostic['frame_delivery_gap_ms']['samples'] > 0


@pytest.mark.parametrize('fresh_arrives', [True, False])
def test_vulkan_startup_requires_fresh_pixels(monkeypatch, tmp_path, fresh_arrives):
    from vd import runtime

    clock=SimpleNamespace(now=100.)
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=lambda:clock.now,
        perf_counter=lambda:clock.now,process_time=lambda:0.))
    calls=[]
    capture=FakeCapture(synthetic=False,fps=60)
    image=np.zeros((240,320,3),np.uint8)

    def next_frame(after=-1,timeout=1.):
        calls.append((after,timeout))
        if after==-1:
            clock.now=100.04
            return Frame(115,image,1.,100.04,100.04,'vulkan_monotonic',False,None,'')
        if after==115 and fresh_arrives:
            clock.now=100.2
            capture.latest=Frame(116,image,100.19,100.2,100.2,
                                 'vulkan_monotonic',False,None,'')
            return capture.latest
        clock.now+=timeout+.000001
        return None

    capture.next=next_frame
    options=dict(seconds=.02,synthetic=False,fps=60,directory=tmp_path/'observe',
        lead_seconds=0,lead_uncertainty=0,capture_source='vulkan',recording=False,
        capture_factory=lambda:capture)

    if fresh_arrives:
        result=runtime.run_session(**options)
        assert result['frames']==1 and result['claims']==0
    else:
        with pytest.raises(RuntimeError,match='No fresh Vulkan ROI frame'):
            runtime.run_session(**options)
    assert calls[:2]==[(-1,65),(115,pytest.approx(64.96))]


@pytest.mark.parametrize('recording', [False, True])
@pytest.mark.parametrize('stale_stream', [False, True], ids=['no-frames', 'unusable-frames'])
def test_vulkan_notices_long_frame_gap_and_recovers_once(monkeypatch,tmp_path,capsys,recording,stale_stream):
    from vd import runtime

    clock=SimpleNamespace(now=1.)
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=lambda:clock.now,
        perf_counter=lambda:clock.now,process_time=lambda:0.))
    monkeypatch.setattr(runtime,'RUNTIME_STATUS_INTERVAL_SECONDS',.5)
    capture=FakeCapture(synthetic=False,fps=60)
    image=np.zeros((240,320,3),np.uint8)
    unusable=[(at,at-1) for at in (1.6,2.2,2.8,3.4,4.05)] + [(4.25,4.35)] if stale_stream else []
    deliveries=[(1.,1.),*unusable,(4.5,4.5)]

    def next_frame(after=-1,timeout=1.):
        sequence=after+1
        if sequence>=len(deliveries) or clock.now+timeout<deliveries[sequence][0]:
            clock.now+=timeout
            return None
        available,media_time=deliveries[sequence]
        clock.now=max(clock.now,available)
        capture.latest=Frame(sequence,image,media_time,clock.now,clock.now,
                             'vulkan_monotonic',False,None,'')
        return capture.latest

    capture.next=next_frame
    directory=tmp_path/'observe'
    result=runtime.run_session(seconds=4.1,synthetic=False,fps=60,directory=directory,
        lead_seconds=0,lead_uncertainty=0,capture_source='vulkan',recording=recording,video_recording=False,
        capture_factory=lambda:capture)

    console=capsys.readouterr().out
    events=[json.loads(line) for line in ((directory/'events.jsonl').read_text() if recording else console).splitlines()]
    waiting,resumed=[e for e in events if e['kind'] in ('CAPTURE_WAITING','CAPTURE_RESUMED')]
    assert waiting['kind']=='CAPTURE_WAITING' and waiting['last_sequence']==0
    assert 3<=waiting['gap_seconds']<=3.021
    assert resumed['kind']=='CAPTURE_RESUMED' and resumed['sequence']==len(deliveries)-1
    assert result['frames']==len(deliveries) and result['claims']==0
    assert result['measurement_reasons'].get('NO_PROMPT')==2
    assert result['performance']['vulkan_unusable_before_cv']==len(unusable)
    if recording:
        from tools.compare_solver_sessions import summarize

        snapshots=[e for e in events if e['kind']=='SOLVER_STATUS']
        assert any(e['waiting_for_capture'] and e['frames']<len(deliveries) for e in snapshots)
        last=summarize(directory)['vulkan_solver_status']
        assert last==snapshots[-1] and not last['waiting_for_capture']
        assert last['frames']==last['held_frames']==len(deliveries)
        assert last['measurement_reasons']==result['measurement_reasons']
        assert last['keydowns']==last['claims']==0
        assert 'SOLVER_STATUS' not in console


@pytest.mark.parametrize('late_measurement', [False, True])
def test_telemetry_preserves_the_terminal_frame(monkeypatch, tmp_path, late_measurement):
    from vd import runtime

    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now,
        perf_counter=lambda: clock.now, process_time=lambda: 0.0))
    capture = FakeCapture(synthetic=False, fps=60)
    times = (1.0, 1.016, 1.045, 1.08, 1.116, 1.15)
    image = np.zeros((240, 320, 3), dtype=np.uint8)

    def next_frame(after=-1, timeout=1.0):
        if after+1 < len(times):
            clock.now = times[after+1]
            capture.latest = Frame(after+1, image, clock.now, clock.now, clock.now,
                                   'test_clock', False, None, 'test_caps')
            return capture.latest
        clock.now += timeout + .000001
        return None

    capture.next = next_frame

    class Detector:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, *, center_hint):
            if timestamp <= times[1]:
                return Measurement(timestamp, (160, 120), .99, Arc(100, 10), None,
                                   (Needle(25, 80, 1, 40, 2),), 'OK')
            if late_measurement and timestamp == times[-1]:
                clock.now += .025
            return Measurement(timestamp, None, 0, None, None, (), 'NO_PROMPT')

    monkeypatch.setattr(runtime, 'Detector', Detector)
    directory = tmp_path/'terminal-frame'
    result = run_session(seconds=.17, synthetic=False, fps=60, directory=directory,
                         lead_seconds=0, lead_uncertainty=0, video_recording=False,
                         capture_factory=lambda: nullcontext(capture))

    rows = [json.loads(line) for line in (directory/'frames.jsonl').read_text().splitlines()]
    last = rows[-1]
    assert result['frames'] == len(times)
    assert result['claims'] == 0
    assert last['sequence'] == len(times)-1
    assert last['state']['reason'] == ('STOPPED' if late_measurement else 'RING_ENDED')
    assert last['state']['measurement']['reason'] == 'NO_PROMPT'
    assert last['state']['measurement_timing']['submitted_at'] == times[-1]
    assert last['state']['measurement_timing']['applied'] is not late_measurement


def test_run_session_applies_and_records_capture_profile(monkeypatch, tmp_path):
    seen = {}

    def fake_capture(**kwargs):
        seen.update(kwargs)
        return FakeCapture(**kwargs)

    monkeypatch.setattr('vd.runtime.PortalCapture', fake_capture)
    directory = tmp_path / 'quiet-profile'
    run_session(seconds=.025, synthetic=False, fps=30, directory=directory,
                lead_seconds=.06, lead_uncertainty=.015, recording=True,
                capture_priority=10, variant='deep-quiet',capture_source='window',
                normalize_window_scale=True)

    manifest = json.loads((directory / 'manifest.json').read_text())
    assert seen == {'synthetic': False, 'fps': 30, 'priority': 10,'source':'window',
                    'normalize_window_scale': True}
    assert manifest['requested_fps'] == 30
    assert manifest['capture_priority'] == 10
    assert manifest['variant'] == 'deep-quiet'
    assert manifest['capture_source'] == 'window'
    assert manifest['normalize_window_scale'] is True
    assert manifest['capture_source_size'] == [1920,1080]
    assert manifest['capture_frame_size'] == [320,240]
    assert manifest['capture_roi'] == [800,420,320,240]


def test_region_runtime_records_the_compact_roi_and_detector_offset(monkeypatch, tmp_path):
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    directory = tmp_path / 'region'
    run_session(seconds=.025, synthetic=False, fps=60, directory=directory,
                lead_seconds=.035, lead_uncertainty=.020, recording=True,
                capture_source='region', video_recording=False)

    manifest = json.loads((directory / 'manifest.json').read_text())
    assert manifest['capture_roi'] == [875,418,180,250]
    assert manifest['capture_frame_size'] == [180,250]
    assert manifest['detector_roi_offset'] == [75,-2]


def test_region_runtime_keeps_normalized_detector_scale_for_1600px_source(monkeypatch, tmp_path):
    class LowResolutionCapture(FakeCapture):
        def next(self, after=-1, timeout=1.0):
            return replace(super().next(after, timeout), source_size=(1600,900))

    monkeypatch.setattr('vd.runtime.PortalCapture', LowResolutionCapture)
    directory = tmp_path / 'region-1600'
    run_session(seconds=.025, synthetic=False, fps=60, directory=directory,
                lead_seconds=.035, lead_uncertainty=.020, recording=True,
                capture_source='region', video_recording=False)

    manifest = json.loads((directory / 'manifest.json').read_text())
    assert manifest['capture_source_size'] == [1600,900]
    assert manifest['detector_ui_scale'] == 1.0


def test_replay_restores_the_recorded_region_detector_offset(monkeypatch, tmp_path):
    seen = {}

    class OffsetDetector:
        def __init__(self, *, roi_offset, ui_scale=1.0):
            seen['roi_offset'] = roi_offset
            seen['ui_scale'] = ui_scale

        def measure(self, image, timestamp, *, center_hint=None):
            return Measurement(timestamp, None, 0, None, None, (), 'NO_PROMPT')

    recording = tmp_path / 'region-replay'
    recording.mkdir()
    (recording / 'manifest.json').write_text(json.dumps({
        'lead_seconds': .035, 'lead_uncertainty': .020,
        'learn_lead': False, 'detector_roi_offset': [80, 0],
        'detector_ui_scale': 1.2,
    }))
    row = {'sequence': 0, 'decision_time': 1.0, 'held': True, 'media_time': 1.0}
    monkeypatch.setattr('vd.runtime.Detector', OffsetDetector)
    monkeypatch.setattr('vd.runtime.read_recording',
                        lambda _: iter(((row, np.zeros((240,180,3), np.uint8)),)))

    replay(recording)

    assert seen['roi_offset'] == (80, 0)
    assert seen['ui_scale'] == 1.2


def test_events_only_run_does_not_submit_video_frames(monkeypatch, tmp_path):
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr('vd.runtime.Engine.snapshot',
                        lambda _: pytest.fail('An omitted idle frame needs no snapshot'))
    directory = tmp_path / 'events-only'
    run_session(seconds=.025, synthetic=False, fps=60, directory=directory,
                lead_seconds=.06, lead_uncertainty=.015, recording=True,
                video_recording=False)

    manifest = json.loads((directory / 'manifest.json').read_text())
    assert manifest['video_recorded'] is False
    assert manifest['video_sampling'] == 'disabled'
    assert manifest['frames_written'] == 0
    assert manifest['events_written'] == 0
    assert manifest['measurement_reasons']['NO_PROMPT'] > 0


def test_run_session_without_seconds_keeps_running_until_interrupted(monkeypatch, tmp_path):
    class InterruptingCapture(FakeCapture):
        def next(self, after=-1, timeout=1.0):
            if after >= 3:
                raise KeyboardInterrupt
            return super().next(after, timeout)

    monkeypatch.setattr('vd.runtime.PortalCapture', InterruptingCapture)
    recording = tmp_path / 'run-until-stopped'
    with pytest.raises(KeyboardInterrupt):
        run_session(seconds=None, synthetic=False, fps=60, directory=recording,
                    lead_seconds=.06, lead_uncertainty=.015, physical=False)

    manifest = json.loads((recording / 'manifest.json').read_text())
    assert manifest['frames_written'] == 1
    assert manifest['video_sampling'] == 'full_rate_during_check_1fps_while_idle'
    assert manifest['runtime_error'] == 'KeyboardInterrupt'
    assert manifest['complete'] is False
    assert manifest['performance']['frame_processing_ms']['samples'] <= 600
    assert manifest['performance']['frame_delivery_gap_ms']['samples'] > 0
    assert manifest['performance']['profile_window_frames'] == 600


class DispatchCapture:
    def __init__(self, *, media_time=1.0, sequence=7, stopping=False, error=None,
                 process_alive=True):
        self.cv = threading.Condition()
        self.latest = Frame(sequence, np.zeros((240, 320, 3), dtype=np.uint8),
                            media_time, media_time, media_time, 'test_clock', False,
                            None, 'test_caps')
        self.sequence = sequence
        self.stopping = stopping
        self.error = error
        self.proc = SimpleNamespace(poll=lambda: None if process_alive else 1)


class DispatchMouse:
    def __init__(self, *, held=True, healthy=True):
        self.lock = threading.RLock()
        self.state = vd_input.MouseState(held, healthy, 'fake_mouse', None)

    def snapshot(self):
        return self.state


class DispatchOutput:
    error = None

    def __init__(self):
        self.pulses = 0

    def pulse(self):
        self.pulses += 1
        return SimpleNamespace(requested_at=1.0, syn_completed_at=1.0)


def planned_engine():
    engine = Engine(lead_seconds=.1, lead_uncertainty=0)
    engine.planner.begin(Arc(96, 8), 60)
    motion = Motion(1.0, 70, 300, 0, 0, 1.0, 6)
    assert engine.planner.update(motion, frame_at=1.0, now=1.0) is not None
    return engine


def test_dispatch_sends_one_pulse_only_for_fresh_capture_and_held_mouse():
    engine = planned_engine()
    output = DispatchOutput()
    result = dispatch(engine, DispatchCapture(), 7, mouse=DispatchMouse(held=True),
                      output=output, clock=lambda: 1.0)
    assert result is not None
    assert output.pulses == 1
    assert [event['kind'] for event in engine.take_events()] == ['PRESS_CLAIM', 'KEYDOWN']


def test_dispatch_rejects_an_old_plan_after_mouse_is_repressed():
    engine = planned_engine()
    engine.bind_input_hold(3)
    assert engine.planner.current is not None
    mouse = DispatchMouse()
    mouse.state = replace(mouse.state, hold_epoch=4)
    output = DispatchOutput()

    assert dispatch(engine, DispatchCapture(), 7, mouse=mouse, output=output,
                    clock=lambda: 1.0) is None
    assert output.pulses == 0
    assert engine.reason == 'LMB_HOLD_CHANGED'
    assert engine.planner.current is None
    assert engine.take_events() == []


def test_busy_space_consumes_only_the_current_attempt_and_keeps_ring_tracking():
    engine = planned_engine()
    engine.active = True
    capture = DispatchCapture()
    mouse = DispatchMouse()

    def pulse():
        raise InputPulseBusy('Previous pulse still held')

    for _ in range(2):
        assert dispatch(engine, capture, 7, mouse=mouse,
                        output=SimpleNamespace(pulse=pulse), clock=lambda: 1.0) is None

    assert engine.active and engine.planner.fired
    assert engine.reason == 'INPUT_BUSY'
    assert [event['kind'] for event in engine.take_events()] == ['PRESS_CLAIM', 'INPUT_BUSY']


def test_dispatch_never_pulses_when_mouse_is_released_or_frame_is_stale():
    engine = planned_engine()
    output = DispatchOutput()
    result = dispatch(engine, DispatchCapture(), 7, mouse=DispatchMouse(held=False),
                      output=output, clock=lambda: 1.0)
    assert result is None
    assert output.pulses == 0

    engine = planned_engine()
    result = dispatch(engine, DispatchCapture(media_time=.9), 7,
                      mouse=DispatchMouse(held=True), output=output, clock=lambda: 1.0)
    assert result is None
    assert output.pulses == 0


def test_dispatch_never_pulses_if_capture_or_mouse_source_is_unhealthy():
    output = DispatchOutput()
    for capture, mouse in (
        (DispatchCapture(stopping=True), DispatchMouse(held=True)),
        (DispatchCapture(error='capture failed'), DispatchMouse(held=True)),
        (DispatchCapture(process_alive=False), DispatchMouse(held=True)),
        (DispatchCapture(), DispatchMouse(held=True, healthy=False)),
    ):
        engine = planned_engine()
        result = dispatch(engine, capture, 7, mouse=mouse, output=output,
                          clock=lambda: 1.0)
        assert result is None
    assert output.pulses == 0


def test_dispatch_sends_one_best_effort_attempt_after_startup_grace():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)
    for at in (1.0,1.02):
        engine.observe(Measurement(at,(160,162.5),.99,Arc(96,10),Arc(107,42),(),
                                   'NO_LINE_CANDIDATE'),now=at)
    early_capture=DispatchCapture(media_time=1.02,sequence=7)

    class Output:
        error=None
        def pulse(self):
            self.pulses+=1
            return SimpleNamespace(requested_at=1.321,syn_completed_at=1.322)

        def __init__(self):
            self.pulses=0

    output=Output()
    early=dispatch(engine,early_capture,7,mouse=DispatchMouse(held=True),output=output,
                   clock=lambda:1.02)
    assert early is None
    assert output.pulses==0

    for at in (1.08,1.14,1.20,1.26,1.30):
        engine.observe(Measurement(at,(160,162.5),.99,Arc(96,10),Arc(107,42),(),
                                   'NO_LINE_CANDIDATE'),now=at)
    at=1.321
    engine.observe(Measurement(at,(160,162.5),.99,Arc(96,10),Arc(107,42),(),
                               'NO_LINE_CANDIDATE'),now=at)
    capture=DispatchCapture(media_time=at,sequence=8)
    result=dispatch(engine,capture,8,mouse=DispatchMouse(held=True),output=output,
                    clock=lambda:at)
    events=engine.take_events()
    assert result.timing_mode=='LAST_CHANCE'
    assert output.pulses==1
    assert any(event['kind']=='KEYDOWN' for event in events)
    assert dispatch(engine,capture,8,mouse=DispatchMouse(held=True),output=output,clock=lambda:at+.001) is None
    assert output.pulses==1


def test_released_mouse_skips_expensive_detector(monkeypatch, tmp_path):
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr(vd_input, 'MouseMonitor', FakeMouse)
    monkeypatch.setattr(vd_input, 'SpaceOutput', FakeOutput)
    def forbidden_measure(*args, **kwargs):
        raise AssertionError('CV must sleep while LMB is released')
    monkeypatch.setattr('vd.runtime.Detector.measure', forbidden_measure)
    result=run_session(seconds=.03,synthetic=False,fps=60,directory=tmp_path/'idle',
                       lead_seconds=.06,lead_uncertainty=.015,physical=True,
                       recording=False)
    assert result['frames']>0


def test_released_mouse_records_only_a_sparse_idle_sample(monkeypatch, tmp_path):
    monkeypatch.setattr('vd.runtime.PortalCapture', FakeCapture)
    monkeypatch.setattr(vd_input, 'MouseMonitor', FakeMouse)
    monkeypatch.setattr(vd_input, 'SpaceOutput', FakeOutput)
    directory=tmp_path/'idle-recording'
    result=run_session(seconds=.06,synthetic=False,fps=60,directory=directory,
                       lead_seconds=.06,lead_uncertainty=.015,physical=True)
    manifest=json.loads((directory/'manifest.json').read_text())
    assert result['frames']>4
    assert manifest['frames_written']==1


def test_dispatch_rechecks_native_source_identity_after_mouse_snapshot():
    engine=planned_engine()
    output=DispatchOutput()
    capture=DispatchCapture()
    native_changed=False
    capture.prediction_current=lambda _:not native_changed
    class Mouse(DispatchMouse):
        def snapshot(self):
            nonlocal native_changed
            native_changed=True
            return super().snapshot()
    assert dispatch(engine,capture,7,mouse=Mouse(),output=output,clock=lambda:1.) is None
    assert output.pulses==0
    assert not engine.planner.fired
    assert engine.planner.current is not None
    assert engine.reason=='NEW_FRAME_PENDING'


def test_confirmation_frame_telemetry_is_kept_without_video(monkeypatch,tmp_path):
    class RingDetector:
        roi_offset=(0,0)
        def __init__(self,**_):
            pass
        def measure(self,image,timestamp,**_):
            return Measurement(timestamp,(160,162.5),.99,Arc(130,10),Arc(141,42),
                (Needle(30,80,.9,30,2),),'OK')
    monkeypatch.setattr('vd.runtime.PortalCapture',FakeCapture)
    monkeypatch.setattr('vd.runtime.Detector',RingDetector)
    directory=tmp_path/'confirm-telemetry'
    run_session(seconds=.035,synthetic=False,fps=60,directory=directory,
        lead_seconds=.035,lead_uncertainty=.020,physical=False,video_recording=False)
    rows=[json.loads(line) for line in (directory/'frames.jsonl').read_text().splitlines()]
    assert rows
    assert rows[0]['state']['reason']=='CONFIRMING_GEOMETRY'
    assert rows[0]['state']['measurement']['great']['start']==130
    assert rows[0]['state']['timing_components']['response_delay']==.035
    assert not (directory/'frames.mp4').exists()
