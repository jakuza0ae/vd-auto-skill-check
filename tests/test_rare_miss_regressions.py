from contextlib import nullcontext
from concurrent.futures import Future
from dataclasses import asdict
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from vd import runtime
from vd.calibration import FreezeObserver
from vd.capture import Frame
from vd.dispatch import dispatch
from vd.engine import Engine
from vd.input_state import InputDeadlineMissed
from vd.motion import Motion
from vd.vision import Arc,Measurement,Needle


TRACES=json.loads((Path(__file__).parent/'fixtures/rare_misses_20261019.json').read_text())['traces']


@pytest.mark.parametrize('trace',TRACES,ids=lambda t:f"{t['session']}-{t['generation']}")
def test_landing_belongs_to_visible_ring_and_preserves_real_overshoots(trace):
    key=trace['keydown']
    observer=FreezeObserver(motion=Motion(**key['prefire_motion']),press_at=key['at'],
        frame_at=key['frame_at'],great=Arc(**key['great']),good=Arc(**key['good']))
    for row in trace['rows']:
        m=row['measurement']
        if not m or row['decision_time']<key['at']:
            continue
        observer.feed(Measurement(m['timestamp'],tuple(m['center']) if m['center'] else None,
            m['prompt_score'],Arc(**m['great']) if m['great'] else None,
            Arc(**m['good']) if m['good'] else None,
            tuple(Needle(**n) for n in m['candidates']),m['reason']))
    landing=observer.finish(trace['end']['reason'])
    if trace['original_landing']['label']=='CV_GOOD':
        assert landing.label=='CV_GOOD'
    elif trace['original_landing']['label']=='UNCONFIRMED':
        # Newly retained same-ring plateaus: two lagged tracks and one small overshoot.
        assert landing.label=='CV_MISS'
        assert not Arc(**key['great']).contains(landing.angle)
    elif key['prefire_motion']['speed']>850:
        assert landing.label=='CV_MISS'
        assert key['great']['start']+key['great']['width']<landing.angle
    else:
        assert landing.label=='CV_GREAT'
        assert Arc(**key['great']).contains(landing.angle)


def test_prompt_loss_without_a_plateau_does_not_invent_a_landing():
    observer=FreezeObserver(motion=Motion(1,20,900,.2,3,1,10),
        press_at=1,frame_at=1,great=Arc(35,10))
    for at in (1.02,1.04,1.06):
        observer.feed(Measurement(at,None,0,None,None,(Needle(140,80,1,40,2),),'NO_PROMPT'))
    assert observer.finish('RING_ENDED').label=='UNCONFIRMED'


@pytest.mark.parametrize(('busy_for','release','invalidate'),[(0,False,False),(.004,False,False),
    (.004,True,False),(0,False,True),(.050,False,False)])
def test_timer_precedes_cv_but_keeps_final_source_and_mouse_checks(monkeypatch,busy_for,release,invalidate):
    clock=SimpleNamespace(now=1.)
    sleeps=[]
    def monotonic():
        clock.now+=.000001
        return clock.now
    def sleep(seconds):
        assert seconds>=0
        sleeps.append(seconds)
        clock.now+=seconds
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=monotonic,sleep=sleep))
    engine=Engine(lead_seconds=0,lead_uncertainty=0)
    engine.target=Arc(40,10)
    engine.center=(160,160)
    engine.active=True
    engine.last_timestamp=1
    engine.planner.begin(engine.target,42.3)
    engine.motion.estimate=Motion(1,42.3,900,.1,2,1,12)
    plan=engine.planner.update(engine.motion.estimate,frame_at=1,now=1)
    frame=SimpleNamespace(sequence=1,media_time=1.,synthetic=False)
    capture=SimpleNamespace(cv=threading.Condition(),stopping=False,error=None,
        proc=SimpleNamespace(poll=lambda:None),latest=frame,
        prediction_current=lambda _:not invalidate and clock.now>=1.003+busy_for,
        prediction_busy=lambda:clock.now<1.003+busy_for and not invalidate)
    mouse=SimpleNamespace(lock=threading.RLock(),snapshot=lambda:SimpleNamespace(
        healthy=True,held=not (release and clock.now>=1.002)))
    presses=[]
    class Output:
        def pulse(self):
            presses.append(clock.now)
            return SimpleNamespace(requested_at=clock.now,syn_completed_at=clock.now)
    assert runtime._service_timer_before_cv(engine,capture,1,mouse=mouse,
        output=Output(),cv_budget=.008)
    if release or invalidate or busy_for>.008:
        assert not presses
    else:
        assert len(presses)==1
        assert presses[0]==pytest.approx(plan.press_at+busy_for,abs=.00021)
        assert engine.planner.fired
        assert engine.take_events()[-1]['plan']['target_grade']=='GREAT'
    # Includes the fake clock ticks spent in final status checks.
    assert clock.now<=1.00901
    assert len(sleeps)<50


def test_cv_is_not_deferred_for_a_distant_target(monkeypatch):
    engine=Engine(lead_seconds=0)
    engine.planner.begin(Arc(40,10),20)
    engine.planner.update(Motion(1,20,900,.1,2,1,12),frame_at=1,now=1)
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=lambda:1.,
        sleep=lambda _:pytest.fail('A distant deadline must allow fresh CV')))
    assert not runtime._service_timer_before_cv(engine,None,1,mouse=None,output=None,cv_budget=.008)


def test_dxgi_pre_cv_budget_reserves_time_for_measured_slow_frames():
    samples = [8.0, 15.83, 52.378]
    assert runtime._cv_budget_seconds(samples, windows_capture=True) == pytest.approx(.053378)
    assert runtime._cv_budget_seconds(samples, windows_capture=False) == pytest.approx(.012)


@pytest.mark.parametrize('source_state', [
    'same_source', 'changed_epoch', 'changed_generation', 'stale', 'released',
    'at_latest_press', 'after_latest_press', 'busy_then_ready',
])
def test_dxgi_timer_with_slow_cv_and_newer_capture(monkeypatch, source_state):
    clock = SimpleNamespace(now=1.0)
    anchor = SimpleNamespace(sequence=1, media_time=1.0, synthetic=False,
                             source_epoch=(41, 1), source_generation=1)
    newer = SimpleNamespace(sequence=2, media_time=1.017, synthetic=False,
                            source_epoch=(41, 1), source_generation=1)
    if source_state == 'changed_epoch':
        newer.source_epoch = (42, 1)
    elif source_state == 'changed_generation':
        newer.source_generation = 2
    elif source_state == 'stale':
        newer.media_time = .9
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=anchor)
    waits = []
    capture.prediction_busy = lambda: source_state == 'busy_then_ready' and clock.now < 1.026
    capture.prediction_current = lambda frame: frame is capture.latest and not capture.prediction_busy()

    def monotonic():
        clock.now += .000001
        if clock.now >= 1.017:
            capture.latest = newer
        return clock.now

    def sleep(seconds):
        assert seconds >= 0
        waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=monotonic, sleep=sleep))
    engine = Engine(lead_seconds=0, lead_uncertainty=0)
    engine.target = Arc(40, 10)
    engine.center = (160, 160)
    engine.active = True
    engine.last_timestamp = anchor.media_time
    engine.planner.begin(engine.target, 22.5)
    engine.motion.estimate = Motion(1.0, 22.5, 900, .1, 2, 1.0, 12)
    plan = engine.planner.update(engine.motion.estimate, frame_at=1.0, now=1.0)
    assert plan.press_at == pytest.approx(1.025)
    def snapshot():
        if source_state in ('at_latest_press', 'after_latest_press'):
            clock.now = plan.latest_press_at - .000001
            if source_state == 'after_latest_press':
                clock.now += .000010
        return SimpleNamespace(healthy=True, held=source_state != 'released' or clock.now < 1.019)

    mouse = SimpleNamespace(lock=threading.RLock(), snapshot=snapshot)
    presses = []

    class Output:
        def pulse(self):
            presses.append(clock.now)
            return SimpleNamespace(requested_at=clock.now, syn_completed_at=clock.now)

    budget = runtime._cv_budget_seconds([52.378], windows_capture=True)
    assert runtime._service_timer_before_cv(engine, capture, anchor.sequence, mouse=mouse,
                                            output=Output(), cv_budget=budget,
                                            dxgi_frame=anchor)
    assert capture.latest is newer
    if source_state in ('same_source', 'at_latest_press', 'busy_then_ready'):
        expected = {'same_source': plan.press_at, 'at_latest_press': plan.latest_press_at,
                    'busy_then_ready': 1.026}[source_state]
        assert presses == [pytest.approx(expected, abs=.000010)]
        keydown = engine.take_events()[-1]
        assert keydown['kind'] == 'KEYDOWN'
        assert keydown['plan']['timing_mode'] == 'PREDICTED'
        assert keydown['frame_at'] == engine.last_timestamp
        assert keydown['capture_frame_at'] == newer.media_time
        assert keydown['capture_frame_sequence'] == newer.sequence
        if source_state == 'busy_then_ready':
            assert 0 in waits
    else:
        assert not presses


@pytest.mark.parametrize('same_source', [True, False])
def test_dxgi_runtime_dispatches_due_prediction_after_capture_timeout(
        monkeypatch, tmp_path, capsys, same_source):
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(runtime, 'time', SimpleNamespace(
        monotonic=lambda: clock.now, perf_counter=lambda: clock.now,
        process_time=lambda: 0.0, sleep=lambda _: None))
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=None)
    image = SimpleNamespace(shape=(240, 320, 3))

    def frame(sequence, timestamp, generation=1):
        return Frame(sequence, image, timestamp, timestamp, timestamp, 'test', False,
                     None, '', source_epoch=(41, 1), source_generation=generation)

    # The fake detector makes the production engine plan a press at 1.050.
    # After the timeout, publication can win the race before dispatch checks it.
    def next_frame(after=-1, timeout=1.0):
        if after < 2:
            clock.now = 1.0 + (after + 1) * .020
            capture.latest = frame(after + 1, clock.now)
            return capture.latest
        if capture.latest.sequence == 2:
            assert clock.now + timeout == pytest.approx(1.050)
            clock.now = 1.051
            capture.latest = frame(3, 1.050, generation=1 if same_source else 2)
        else:
            clock.now = 2.0
        return None

    capture.next = next_frame
    capture.prediction_current = lambda sample: sample is capture.latest

    class Detector:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, *, center_hint):
            angle = 20.0 + (timestamp - 1.0) * 500
            return Measurement(timestamp, (160, 120), 1.0, Arc(40, 10), None,
                               (Needle(angle, 80, 1, 40, 2),), 'OK')

    monkeypatch.setattr(runtime, 'Detector', Detector)
    result = runtime.run_session(seconds=.1, synthetic=False, fps=50, directory=tmp_path,
        lead_seconds=0, lead_uncertainty=0, recording=False, capture_source='dxgi',
        capture_factory=lambda: nullcontext(capture))

    claims = [event for event in map(json.loads, capsys.readouterr().out.splitlines())
              if event['kind'] == 'PRESS_CLAIM']
    assert result['frames'] == 3
    assert result['physical_presses'] == 0
    assert result['claims'] == len(claims) == int(same_source)
    if same_source:
        assert claims[0]['at'] == pytest.approx(1.051)
        assert claims[0]['plan']['timing_mode'] == 'PREDICTED'


@pytest.mark.parametrize('ring_visible', [False, True])
def test_blocked_vulkan_fallback_waits_for_the_new_frame(monkeypatch, tmp_path, capsys, ring_visible):
    clock = SimpleNamespace(now=1.)
    monkeypatch.setattr(runtime, 'time', SimpleNamespace(
        monotonic=lambda:clock.now, perf_counter=lambda:clock.now, process_time=lambda:0.))
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda:None), latest=None)
    image = SimpleNamespace(shape=(240, 320, 3))
    timestamps = (1., 1.02, 1.04, 1.06)

    def next_frame(after=-1, timeout=1.):
        sequence = after + 1
        if sequence >= len(timestamps):
            clock.now += timeout + .000001
            return None
        clock.now = timestamps[sequence]
        capture.latest = Frame(sequence, image, clock.now, clock.now, clock.now,
                               'vulkan_monotonic', False, None, '')
        return capture.latest

    capture.next = next_frame
    capture.prediction_current = lambda frame:frame.sequence != 2

    class Detector:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, *, center_hint):
            clock.now += .002
            if timestamp == timestamps[-1] and not ring_visible:
                return Measurement(timestamp, None, 0, None, None, (), 'NO_PROMPT')
            angle = (91, 99, 107, 115)[timestamps.index(timestamp)]
            return Measurement(timestamp, (160, 120), 1., Arc(96, 10), None,
                               (Needle(angle, 80, 1, 40, 2),), 'OK')

    monkeypatch.setattr(runtime, 'Detector', Detector)
    result = runtime.run_session(seconds=.09, synthetic=False, fps=50, directory=tmp_path,
        lead_seconds=0, lead_uncertainty=0, recording=False, capture_source='vulkan',
        capture_factory=lambda:nullcontext(capture))

    claims = [event for event in map(json.loads, capsys.readouterr().out.splitlines())
              if event['kind'] == 'PRESS_CLAIM']
    assert result['claims'] == len(claims) == int(ring_visible)
    if ring_visible:
        assert claims[0]['at'] == pytest.approx(1.062)
        assert claims[0]['plan']['timing_mode'] == 'LAST_CHANCE'


@pytest.mark.parametrize('case', ['retime', 'slow_cv', 'ring_lost', 'reheld',
                                  'late_submit', 'new_source_at_deadline', 'post_cv_stats'])
def test_vulkan_runtime_services_timer_during_cv(monkeypatch, tmp_path, capsys, case):
    clock = SimpleNamespace(now=1.0)
    near_deadline = case in ('late_submit', 'new_source_at_deadline')

    def monotonic():
        if near_deadline:
            clock.now += .000005  # Advance the clock during fine polling.
        return clock.now

    monkeypatch.setattr(runtime, 'time', SimpleNamespace(
        monotonic=monotonic, perf_counter=lambda: clock.now,
        process_time=lambda: 0.0,
        sleep=lambda seconds:setattr(clock, 'now', clock.now + max(seconds, .00005))))
    image = SimpleNamespace(shape=(240, 320, 3))
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=None)
    last_at = 1.04933 if near_deadline else (1.0365 if case in ('slow_cv', 'reheld') else 1.0465)
    times = (1.0, 1.015, 1.032, last_at)

    def next_frame(after=-1, timeout=1.0):
        if after+1 < len(times):
            clock.now = times[after+1]
            epoch = 2 if case == 'new_source_at_deadline' and after == 2 else 1
            capture.latest = Frame(after+1, image, clock.now, clock.now, clock.now,
                                   'test', False, None, '', source_epoch=(41,epoch),
                                   source_generation=1)
            return capture.latest
        clock.now += timeout + .000001
        return None

    capture.next = next_frame
    submissions = []

    if near_deadline:
        reservations = []
        capture.set_dispatch_deadline = lambda deadline, *, defer_conversion_until: reservations.append(
            (capture.latest.sequence, deadline, defer_conversion_until))
        record_sample = runtime._record_sample

        def delayed_sample(samples, name, value, lifetime_max):
            if name == 'frame_age_ms' and capture.latest.sequence == 3:
                # Recorded seq 15987 arrived 0.67 ms before the timer and
                # pre-CV processing took 6.78 ms.
                clock.now += .00678
            record_sample(samples, name, value, lifetime_max)

        monkeypatch.setattr(runtime, '_record_sample', delayed_sample)
    elif case=='post_cv_stats':
        record_sample = runtime._record_sample

        def delayed_sample(samples, name, value, lifetime_max):
            if name == 'active_cv_ms' and capture.latest.sequence == 3:
                clock.now += .010
            record_sample(samples, name, value, lifetime_max)

        monkeypatch.setattr(runtime, '_record_sample', delayed_sample)

    class Worker:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def submit(self, fn, detector, frame, center):
            submissions.append(frame.sequence)
            if case not in ('retime','post_cv_stats'):
                # CV begins 13.5 ms ahead of the center and finishes 9.5 ms late.
                # The runtime cannot predict this delay from earlier fast frames.
                elapsed = .023 if case in ('slow_cv', 'reheld') else .0035
                if near_deadline:
                    elapsed = .0061
                finished_at = clock.now + elapsed

                class InFlightMeasurement:
                    def done(self):
                        return clock.now >= finished_at

                    def result(self, timeout=None):
                        if timeout is not None and clock.now + timeout < finished_at:
                            clock.now += timeout
                            raise TimeoutError
                        clock.now = max(clock.now, finished_at)
                        result = fn(detector, frame, center)
                        return runtime._FrameMeasurement(result.measurement, elapsed*1000, 2., finished_at)

                return InFlightMeasurement()
            clock.now += .001
            future = Future()
            future.set_result(fn(detector, frame, center))
            return future

    class Detector:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, *, center_hint=None):
            angle = 20.0 + (timestamp - 1.0) * 500
            if timestamp == times[-1]:
                if case=='ring_lost':
                    return Measurement(timestamp, None, 0, None, None, (), 'NO_PROMPT')
                if case in ('slow_cv', 'reheld') and not submissions:
                    clock.now += .023
                elif case=='retime':
                    angle -= 1
                elif case=='post_cv_stats':
                    angle += 2.5
            return Measurement(timestamp, (160, 120), 1.0, Arc(40, 10), None,
                               (Needle(angle, 80, 1, 40, 2),), 'OK')

    monkeypatch.setattr(runtime, 'Detector', Detector)
    monkeypatch.setattr(runtime, 'ThreadPoolExecutor', Worker)
    if case=='reheld':
        from vd import input as vd_input

        mouse = SimpleNamespace(lock=threading.RLock(),
            snapshot=lambda: SimpleNamespace(held=True, healthy=True,
                                             hold_epoch=int(clock.now>=1.045)))

        def pulse():
            pytest.fail('The timer existed before the current LMB hold')

        output = SimpleNamespace(error=None, pulse=pulse)
        monkeypatch.setattr(vd_input, 'MouseMonitor', lambda: nullcontext(mouse))
        monkeypatch.setattr(vd_input, 'SpaceOutput', lambda: nullcontext(output))
    result = runtime.run_session(seconds=.09, synthetic=False, fps=60, directory=tmp_path,
        lead_seconds=0, lead_uncertainty=0, recording=False, capture_source='vulkan',
        capture_factory=lambda: nullcontext(capture), physical=case=='reheld')

    claims = [event for event in map(json.loads, capsys.readouterr().out.splitlines())
              if event['kind'] == 'PRESS_CLAIM']
    assert result['physical_presses'] == 0
    if near_deadline:
        assert submissions == []
        assert (2, pytest.approx(1.05), pytest.approx(1.058)) in reservations
        if case == 'new_source_at_deadline':
            assert result['claims'] == len(claims) == 0
            return
        assert result['claims'] == len(claims) == 1
        assert claims[0]['at'] == pytest.approx(1.05, abs=.0001)
        assert claims[0]['plan']['timing_mode'] == 'PREDICTED'
        assert result['performance']['deadline_cv_deferrals'] == 1
        return
    assert submissions == [3]
    if case in ('ring_lost','reheld'):
        assert result['claims'] == len(claims) == 0
        reason = 'RING_NOT_VISIBLE' if case=='ring_lost' else 'LMB_HOLD_CHANGED'
        assert result['reasons'][reason] == 1
        return
    assert result['claims'] == len(claims) == 1
    assert claims[0]['plan']['target_phase'] == 45
    if case=='slow_cv':
        assert claims[0]['at'] == pytest.approx(1.05, abs=.0003)
        assert claims[0]['plan']['timing_mode'] == 'PREDICTED'
        assert result['performance']['vulkan_claims_during_cv'] == 1
    elif case=='post_cv_stats':
        assert claims[0]['at'] == pytest.approx(1.0475)
        assert claims[0]['plan']['timing_mode'] == 'LAST_CHANCE'
    else:
        assert 1.052 < claims[0]['at'] < 1.054


@pytest.mark.parametrize('case', ['stuck', 'released', 'recovers'])
def test_runtime_bounds_busy_publication_retries(monkeypatch, tmp_path, capsys, case):
    clock = SimpleNamespace(now=1.)
    short_waits = []

    def sleep(seconds):
        clock.now += max(.0001, seconds)

    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now,
        perf_counter=lambda: clock.now, process_time=lambda: 0., sleep=sleep))
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=None)
    image = SimpleNamespace(shape=(240, 320, 3))
    times = (1., 1.015, 1.032)

    def next_frame(after=-1, timeout=1.):
        if after+1 < len(times):
            clock.now = times[after+1]
            capture.latest = Frame(after+1, image, clock.now, clock.now, clock.now,
                                   'vulkan_monotonic', False, None, '')
            return capture.latest
        if timeout <= .001:
            short_waits.append(clock.now)
        sleep(timeout)
        return None

    capture.next = next_frame
    capture.prediction_busy = lambda: clock.now >= 1.05 and (case=='stuck' or clock.now < 1.054)
    capture.prediction_current = lambda _: not capture.prediction_busy()

    class Detector:
        roi_offset = (0, 0)

        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, **_):
            angle = 20 + (timestamp-1.)*500
            return Measurement(timestamp, (160, 120), 1., Arc(40, 10), None,
                               (Needle(angle, 80, 1, 40, 2),), 'OK')

    monkeypatch.setattr(runtime, 'Detector', Detector)

    if case=='released':
        from vd import input as vd_input

        class Mouse:
            lock = threading.RLock()

            def snapshot(self):
                return SimpleNamespace(held=not 1.0505 <= clock.now < 1.053, healthy=True)

        class Output:
            error = None

            def pulse(self):
                pytest.fail('A later LMB hold cannot inherit the blocked timer')

        monkeypatch.setattr(vd_input, 'MouseMonitor', lambda: nullcontext(Mouse()))
        monkeypatch.setattr(vd_input, 'SpaceOutput', lambda: nullcontext(Output()))

    result = runtime.run_session(seconds=.25, synthetic=False, fps=60,
        directory=tmp_path, lead_seconds=0, lead_uncertainty=0, recording=False,
        capture_source='vulkan', capture_factory=lambda: nullcontext(capture),
        physical=case=='released')

    assert result['claims'] == int(case=='recovers')
    assert short_waits and max(short_waits) < 1.12
    assert len(short_waits) <= 40
    events = list(map(json.loads, capsys.readouterr().out.splitlines()))
    if case=='recovers':
        claim, = [event for event in events if event['kind']=='PRESS_CLAIM']
        assert claim['at'] == pytest.approx(1.054, abs=.0002)
        assert claim['plan']['timing_mode'] == 'PREDICTED'
    if case=='released':
        assert any(event['kind']=='END' and event['reason']=='LMB_RELEASED' for event in events)


def test_vulkan_timer_waits_for_new_motion_after_capture_stalls():
    engine=Engine(lead_seconds=0)
    target=Arc(96,10)

    def observe(at, angle):
        engine.observe(Measurement(at,(160,120),.98,target,None,
            (Needle(angle,80,1,40,2),),'OK'),now=at+.006)
        return Frame(round(at*1000),None,at,at+.006,at+.006,'vulkan_monotonic',False,None,'')

    for i in range(5):
        frame=observe(1+i*.016,67+i*4.8)
    plan=engine.planner.current
    assert plan is not None
    clock=SimpleNamespace(now=plan.press_at)
    capture=SimpleNamespace(cv=threading.Condition(),stopping=False,error=None,
                            proc=SimpleNamespace(poll=lambda:None),latest=frame)
    mouse=SimpleNamespace(lock=threading.RLock(),snapshot=lambda:SimpleNamespace(held=True,healthy=True))
    presses=[]

    def pulse():
        presses.append(clock.now)
        return SimpleNamespace(requested_at=clock.now,syn_completed_at=clock.now)

    output=SimpleNamespace(pulse=pulse)
    for _ in range(2):
        assert dispatch(engine,capture,frame.sequence,mouse=mouse,output=output,
                        clock=lambda:clock.now) is None
    assert not presses
    assert any(e['kind']=='CAPTURE_STALLED' for e in engine.take_events())

    observe(1.16,90)
    capture.latest=observe(1.176,96)
    recovered=engine.planner.current
    assert recovered is not None and recovered.timing_mode=='PREDICTED'
    clock.now=recovered.press_at
    assert dispatch(engine,capture,capture.latest.sequence,mouse=mouse,output=output,
                    clock=lambda:clock.now) is recovered
    assert presses==[recovered.press_at]


@pytest.mark.parametrize('prepared', [False, True], ids=['timer', 'prepared-plan'])
@pytest.mark.parametrize('fps, frame_age, fresh', [
    (60, .020, True), (60, .050, False), (30, .050, True), (30, .070, False),
], ids=['60fps-fresh', '60fps-stalled', '30fps-fresh', '30fps-stalled'])
def test_vulkan_fallback_needs_recent_pixels(prepared, fps, frame_age, fresh):
    engine = Engine(lead_seconds=0)
    target = Arc(96, 10)

    def observe(at):
        engine.observe(Measurement(at, (160, 120), .98, target, None, (), 'NO_NEEDLE'),
                       now=at + .006)

    observe(1.)
    observe(1.02)
    deadline = engine.attempt_at
    frame_at = deadline - frame_age
    for n in reversed(range(1 + int((frame_at - 1.02) * fps))):
        observe(frame_at - n / fps)
    frame = Frame(7, None, frame_at, frame_at+.006, frame_at+.006,
                  'vulkan_monotonic', False, None, '')
    if prepared:
        engine.planner.attempt_now(frame_at=frame_at, now=deadline, reason='NO_NEEDLE')
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda:None), latest=frame)
    mouse = SimpleNamespace(lock=threading.RLock(),
                            snapshot=lambda:SimpleNamespace(held=True, healthy=True))
    send_deadlines = []

    def pulse_before(send_by):
        send_deadlines.append(send_by)
        return SimpleNamespace(requested_at=deadline, syn_completed_at=deadline)

    result = dispatch(engine, capture, frame.sequence, mouse=mouse,
                      output=SimpleNamespace(pulse_before=pulse_before), clock=lambda:deadline)
    if fresh:
        assert result.timing_mode == 'LAST_CHANCE'
        assert send_deadlines == pytest.approx([frame_at + max(.040, 2 / fps)])
    else:
        assert result is None and not send_deadlines
        assert any(event['kind'] == 'CAPTURE_STALLED' for event in engine.take_events())


@pytest.mark.parametrize('backend', ['dxgi', 'vulkan'])
@pytest.mark.parametrize('case', [
    'ordinary', 'publishing', 'detector_failed', 'late_gate', 'early_measurement', 'late_measurement',
])
def test_planned_press_while_cv_is_in_flight(monkeypatch, backend, case):
    clock = SimpleNamespace(now=1.0)
    frame = Frame(1, None, 1.0, 1.0, 1.0, 'test', False, None, '',
                  source_epoch=(41, 1), source_generation=1)
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=frame)
    engine = Engine(lead_seconds=0, lead_uncertainty=0)
    engine.target = Arc(40, 10)
    engine.active = True
    engine.last_timestamp = frame.media_time
    engine.planner.begin(engine.target, 22.5)
    engine.motion.estimate = Motion(1.0, 22.5, 900, .1, 2, 1.0, 12)
    plan = engine.planner.update(engine.motion.estimate, frame_at=1.0, now=1.0)
    capture.prediction_busy = lambda: case=='publishing' and clock.now < plan.press_at + .001
    capture.prediction_current = lambda sample: sample is capture.latest and not capture.prediction_busy()
    measurement = Measurement(1.0, None, 0, None, None, (), 'NO_PROMPT')
    missed = []

    def complete(wall_ms=65, cpu_ms=4):
        future.set_result(runtime._FrameMeasurement(measurement, wall_ms, cpu_ms, clock.now))

    def sleep(seconds):
        clock.now += max(seconds, .0001)
        if case=='detector_failed' and clock.now >= plan.press_at:
            future.set_exception(RuntimeError('detector failed'))
        if case=='early_measurement' and clock.now >= plan.press_at-.003:
            complete(17, 3)
        if case=='late_measurement' and clock.now >= plan.press_at:
            clock.now = plan.press_at + .0003
            complete()
        if clock.now >= 1.065:
            missed.append(True)
            complete()

    class TimedFuture(Future):
        def result(self, timeout=None):
            if not self.done() and timeout is not None:
                sleep(timeout)
                timeout = 0
            return super().result(timeout=timeout)

    future = TimedFuture()

    def pulse():
        assert case in ('ordinary', 'publishing')
        expected = plan.press_at + {'publishing':.001}.get(case,0)
        assert clock.now == pytest.approx(expected, abs=.0001)
        if not future.done():
            complete()
        return SimpleNamespace(requested_at=clock.now, syn_completed_at=clock.now)

    def snapshot():
        if case=='late_gate':
            clock.now = plan.latest_press_at + .001
            complete()
        return SimpleNamespace(held=True, healthy=True)

    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    mouse = SimpleNamespace(lock=threading.RLock(), snapshot=snapshot)
    def wait():
        return runtime._wait_for_measurement(future, engine, capture, frame, mouse=mouse,
            output=SimpleNamespace(pulse=pulse), stop_at=None,
            same_source_as=frame if backend=='dxgi' else None)

    if case=='detector_failed':
        with pytest.raises(RuntimeError, match='detector failed'):
            wait()
        assert engine.take_events() == []
        return
    if case=='early_measurement':
        result, dispatched = wait()
        assert result == runtime._FrameMeasurement(measurement, 17, 3, clock.now)
        assert not dispatched
        assert clock.now < plan.press_at
        assert engine.planner.current is plan
        assert engine.take_events() == []
        return

    expected_dispatch = case not in ('late_gate', 'late_measurement')
    result, dispatched = wait()
    assert result == runtime._FrameMeasurement(measurement, 65, 4, clock.now)
    assert dispatched == expected_dispatch
    assert not missed
    assert [row['kind'] for row in engine.take_events()] == (
        ['PRESS_CLAIM', 'KEYDOWN'] if expected_dispatch else [])


@pytest.mark.parametrize('case,expected_checks,expected_claims', [
    ('late_wake', 1, 1), ('completed_cv', 0, 0), ('expired_window', 0, 0),
    ('busy_on_late_wake', 1, 0), ('busy_retry_expired', 1, 0),
])
def test_vulkan_late_wake_checks_remaining_great_window_once(
        monkeypatch, case, expected_checks, expected_claims):
    frame = Frame(1, None, 1., 1., 1., 'vulkan_monotonic', False, None, '',
                  source_epoch=(41, 1), source_generation=1)
    engine = Engine(lead_seconds=0, lead_uncertainty=0)
    engine.target = Arc(40, 10)
    engine.active = True
    engine.last_timestamp = frame.media_time
    engine.planner.begin(engine.target, 32.5)
    engine.motion.estimate = Motion(1., 32.5, 500, .1, 2, 1., 12)
    plan = engine.planner.update(engine.motion.estimate, frame_at=1., now=1.)
    checks = []
    claims = []
    measurement = object()
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
        proc=SimpleNamespace(poll=lambda: None), latest=frame,
        prediction_current=lambda _: case not in ('busy_on_late_wake', 'busy_retry_expired'),
        prediction_busy=lambda: case in ('busy_on_late_wake', 'busy_retry_expired'))
    clock = SimpleNamespace(now=(plan.press_at if case=='busy_retry_expired'
                                 else plan.press_at-.0005))
    completed = False

    def sleep(_):
        nonlocal completed
        clock.now = (plan.latest_press_at+.0001 if case=='expired_window'
                     else plan.press_at+.006)
        completed = case=='completed_cv'

    def pulse():
        claims.append(clock.now)
        return SimpleNamespace(requested_at=clock.now, syn_completed_at=clock.now)

    def checked_dispatch(*args, **kwargs):
        checks.append(clock.now)
        return dispatch(*args, **kwargs)

    monkeypatch.setattr(runtime, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    monkeypatch.setattr(runtime, 'dispatch', checked_dispatch)
    mouse = SimpleNamespace(lock=threading.RLock(),
                            snapshot=lambda: SimpleNamespace(held=True, healthy=True))
    future = SimpleNamespace(done=lambda: completed, result=lambda: measurement)

    result, dispatched = runtime._wait_for_measurement(future, engine, capture, frame,
        mouse=mouse, output=SimpleNamespace(pulse=pulse), stop_at=None)

    assert result is measurement
    assert dispatched == bool(expected_claims)
    assert len(checks) == expected_checks
    assert len(claims) == expected_claims
    if claims:
        assert plan.press_at+.005 < claims[0] <= plan.latest_press_at
        assert abs(engine.motion.estimate.phase_at(claims[0])-45) <= 5


@pytest.mark.parametrize('first_offset,second_offset,gate_delay,claims', [
    (-.002, .006, 0., 1), (0., .004, 0., 1), (0., .006, 0., 0), (0., .004, .002, 0),
])
def test_publication_retry_limit_survives_timer_handoff(first_offset,second_offset,gate_delay,claims):
    engine=Engine(lead_seconds=0,lead_uncertainty=0)
    engine.target=Arc(40,10)
    engine.active=True
    engine.last_timestamp=1.
    engine.planner.begin(engine.target,32.5)
    engine.motion.estimate=Motion(1.,32.5,500,.1,2,1.,12)
    plan=engine.planner.update(engine.motion.estimate,frame_at=1.,now=1.)
    frame=Frame(1,None,1.,1.,1.,'vulkan_monotonic',False,None,'')
    clock=SimpleNamespace(now=plan.press_at+first_offset)
    capture=SimpleNamespace(cv=threading.Condition(),latest=frame,stopping=False,error=None,
                            proc=SimpleNamespace(poll=lambda: None),prediction_busy=lambda: True,
                            prediction_current=lambda _: False)
    assert dispatch(engine,capture,1,clock=lambda:clock.now,predicted_only=True) is None
    assert engine.reason=='CAPTURE_WRITING'

    capture.prediction_current=lambda _: True
    clock.now=plan.press_at+second_offset
    assert clock.now<plan.latest_press_at

    def mouse_snapshot():
        clock.now+=gate_delay
        return SimpleNamespace(held=True,healthy=True)

    mouse=SimpleNamespace(lock=threading.RLock(),snapshot=mouse_snapshot)
    assert int(dispatch(engine,capture,1,clock=lambda:clock.now,mouse=mouse) is not None)==claims
    assert sum(e['kind']=='PRESS_CLAIM' for e in engine.take_events())==claims

    if not claims:
        revised=engine.planner.update(Motion(1.029,44,500,.1,2,1.029,12),
                                      frame_at=1.029,now=clock.now)
        assert revised is not plan and revised.timing_mode=='PREDICTED'
        assert dispatch(engine,capture,1,clock=lambda:clock.now) is revised


@pytest.mark.parametrize('late_stage', ['mouse', 'native_send', 'claim_serialization'])
def test_bounded_session_expires_during_the_final_input_gate(monkeypatch, late_stage):
    engine=Engine(lead_seconds=0,lead_uncertainty=0)
    engine.target=Arc(40,10)
    engine.active=True
    engine.last_timestamp=1.
    engine.planner.begin(engine.target,32.5)
    motion=Motion(1.,32.5,500,.1,2,1.,12)
    engine.motion.estimate=motion
    plan=engine.planner.update(motion,frame_at=1.,now=1.)
    stop_at=plan.press_at+.001
    clock=SimpleNamespace(now=plan.press_at)
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=lambda:clock.now))
    frame=Frame(1,None,1.,1.,1.,'vulkan_monotonic',False,None,'')
    capture=SimpleNamespace(cv=threading.Condition(),latest=frame,stopping=False,error=None,
                            proc=SimpleNamespace(poll=lambda:None))
    sends=[]

    if late_stage=='claim_serialization':
        def delayed_asdict(value):
            if value is plan:
                clock.now += .002
            return asdict(value)

        monkeypatch.setattr('vd.engine.asdict',delayed_asdict)

    def mouse_snapshot():
        if late_stage=='mouse':
            clock.now=stop_at+.001
        return SimpleNamespace(held=True,healthy=True)

    def pulse_before(deadline):
        if late_stage=='native_send':
            clock.now=stop_at+.001
        if clock.now>deadline:
            raise InputDeadlineMissed()
        sends.append(clock.now)
        return SimpleNamespace(requested_at=clock.now,syn_completed_at=clock.now)

    mouse=SimpleNamespace(lock=threading.RLock(),snapshot=mouse_snapshot)
    future=SimpleNamespace(done=lambda:False,result=lambda:None)
    _, claimed=runtime._wait_for_measurement(future,engine,capture,frame,mouse=mouse,
        output=SimpleNamespace(pulse_before=pulse_before),stop_at=stop_at)

    events=engine.take_events()
    kinds=[event['kind'] for event in events]
    if late_stage=='claim_serialization':
        assert claimed and sends==[plan.press_at]
        assert clock.now>stop_at
        assert kinds==['PRESS_CLAIM','KEYDOWN']
        assert events[0]['at']==plan.press_at and events[0]['plan']==asdict(plan)
    else:
        assert not claimed and not sends
        assert kinds==([] if late_stage=='mouse' else ['PRESS_CLAIM','INPUT_DEADLINE_MISSED'])


def test_dxgi_late_native_input_keeps_the_generation_consumed():
    engine = Engine(lead_seconds=0, lead_uncertainty=0)
    engine.target = Arc(40, 10)
    engine.active = True
    engine.last_timestamp = 1.0
    engine.planner.begin(engine.target, 22.5)
    engine.motion.estimate = Motion(1.0, 22.5, 900, .1, 2, 1.0, 12)
    plan = engine.planner.update(engine.motion.estimate, frame_at=1.0, now=1.0)
    frame = Frame(1, None, 1.0, 1.0, 1.0, 'test', False, None, '')
    capture = SimpleNamespace(cv=threading.Condition(), stopping=False, error=None,
                              proc=SimpleNamespace(poll=lambda: None), latest=frame)
    mouse = SimpleNamespace(lock=threading.RLock(), snapshot=lambda: SimpleNamespace(held=True, healthy=True))
    clock = SimpleNamespace(now=plan.press_at)
    limits = []

    def pulse_before(deadline):
        limits.append(deadline)
        clock.now += .015
        assert clock.now > deadline
        raise InputDeadlineMissed()

    output = SimpleNamespace(pulse_before=pulse_before)
    for _ in range(2):
        assert dispatch(engine, capture, frame.sequence, mouse=mouse, output=output,
                        clock=lambda: clock.now) is None
    assert engine.active and engine.planner.fired
    assert limits == [plan.latest_press_at]
    assert [row['kind'] for row in engine.take_events()] == [
        'PRESS_CLAIM', 'INPUT_DEADLINE_MISSED']


@pytest.mark.parametrize(('session','generation'),[
    ('20261017_002255_609230',45),('20261018_213036_227179',11),
    ('20261018_213036_227179',22)])
def test_recorded_cv_work_cannot_cover_a_due_white_center_timer(monkeypatch,session,generation):
    from vd.planning import Plan
    trace=next(t for t in TRACES if t['session']==session and t['generation']==generation)
    key=trace['keydown']
    crossed=[(previous,row) for previous,row in zip(trace['rows'],trace['rows'][1:])
        if previous['plan'] is not None
        and row['received_time']<previous['plan']['press_at']<row['decision_time']<key['at']]
    previous,row=crossed[-1]
    clock=SimpleNamespace(now=row['received_time'])
    def monotonic():
        clock.now+=.0000001
        return clock.now
    monkeypatch.setattr(runtime,'time',SimpleNamespace(monotonic=monotonic,
        sleep=lambda seconds:setattr(clock,'now',clock.now+seconds)))
    engine=Engine(lead_seconds=.004)
    plan=Plan(**previous['plan'])
    engine.planner.current=plan
    engine.planner.generation=plan.generation
    engine.planner.version=plan.version
    engine.planner.target=Arc(**key['great'])
    engine.target=engine.planner.target
    capture=SimpleNamespace(cv=threading.Condition(),stopping=False,error=None,
        proc=SimpleNamespace(poll=lambda:None),latest=SimpleNamespace(
            sequence=row['sequence'],media_time=row['media_time'],synthetic=False),
        prediction_current=lambda _:True)
    claims=[]
    class Output:
        def pulse(self):
            claims.append(clock.now)
            return SimpleNamespace(requested_at=clock.now,syn_completed_at=clock.now)
    mouse=SimpleNamespace(lock=threading.RLock(),snapshot=lambda:SimpleNamespace(healthy=True,held=True))
    assert runtime._service_timer_before_cv(engine,capture,row['sequence'],mouse=mouse,
        output=Output(),cv_budget=.012)
    assert len(claims)==1
    assert claims[0]==pytest.approx(plan.press_at,abs=.000002)
    gain=key['at']-claims[0]
    assert gain>.002
    # Timing-only counterfactual: unchanged response and speed, not a game verdict.
    original_angle=(178.1381987631321 if generation==22 else trace['original_landing']['angle'])
    modelled_angle=(original_angle-gain*key['prefire_motion']['speed'])%360
    assert Arc(**key['great']).contains(modelled_angle)


def test_audit_keeps_missing_manifest_sessions_and_rescores_their_evidence(tmp_path):
    from tools.audit_solver_coverage import audit
    trace=next(t for t in TRACES if t['session']=='20261015_183945_769904')
    key=trace['keydown']
    events=[dict(kind='BEGIN',generation=key['generation']),key,trace['end'],
        dict(kind='CV_LANDING',generation=key['generation'],landing=trace['original_landing'])]
    (tmp_path/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
    (tmp_path/'frames.jsonl').write_text(''.join(json.dumps(dict(row,
        state=dict(generation=key['generation'],measurement=row['measurement'])))+'\n'
        for row in trace['rows']))
    result=audit(tmp_path,rescore=True)
    assert result['manifest_present'] is False
    assert result['keydowns']==result['checks_with_keydown']==1
    assert result['duplicate_keydowns']==0
    assert result['cv_landings']=={'CV_MISS':1}
    assert result['rescored_cv']['labels']=={'CV_GREAT':1}
    assert result['game_outcomes_measured'] is False
