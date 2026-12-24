import pytest

from vd.vulkan_capture import VulkanCapture


class FakeClock:
    def __init__(self, start=10.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        self.now+=.000001
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_vulkan_capture_timeout_does_not_oversleep_short_dispatch_deadline(monkeypatch):
    capture = VulkanCapture.__new__(VulkanCapture)
    capture.stopping = False
    capture.error = None
    capture._snapshot = lambda **_: None

    clock = FakeClock()
    monkeypatch.setattr('vd.vulkan_capture.time.monotonic', clock.monotonic)
    monkeypatch.setattr('vd.vulkan_capture.time.sleep', clock.sleep)

    started = clock.monotonic()
    assert capture.next(after=1, timeout=.0007) is None
    elapsed = clock.monotonic() - started

    assert .0007<=elapsed<=.00071
    assert not clock.sleeps


def test_real_snapshot_odd_seqlock_respects_submillisecond_deadline(monkeypatch,tmp_path):
    import struct
    from test_vulkan_capture_source import write_snapshot
    shm=tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm)
    data=bytearray(shm.read_bytes())
    struct.pack_into('=I',data,20,3)
    shm.write_bytes(data)
    capture=VulkanCapture(shm_path=shm)
    assert capture._ensure_mapping()
    clock=FakeClock()
    monkeypatch.setattr('vd.vulkan_capture.time.monotonic',clock.monotonic)
    monkeypatch.setattr('vd.vulkan_capture.time.sleep',clock.sleep)
    try:
        assert capture.next(after=1,timeout=.0007) is None
        assert .0007<=clock.now-10<=.00071
        assert not clock.sleeps
    finally:
        capture.close()


def test_unchanged_sequence_does_not_copy_roi_bytes(tmp_path):
    from test_vulkan_capture_source import write_snapshot,HEADER_SIZE
    shm=tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm,capture_count=7)

    class TrackedBytes(bytearray):
        reads=0
        def __getitem__(self,key):
            if isinstance(key,slice) and (key.start or 0)>=HEADER_SIZE:
                self.reads+=1
            return super().__getitem__(key)
        def close(self):
            pass

    capture=VulkanCapture(shm_path=shm)
    data=TrackedBytes(shm.read_bytes())
    capture._mapping=data
    capture._ensure_mapping=lambda:True
    try:
        assert capture._snapshot(after=7) is None
        assert data.reads==0
        assert capture._snapshot(after=6)['count']==7
        assert data.reads==1
    finally:
        capture.close()


@pytest.mark.parametrize('dispatch_delay',[None,.020,.050])
def test_fine_polling_is_reserved_for_pending_dispatch(monkeypatch,dispatch_delay):
    capture=VulkanCapture.__new__(VulkanCapture)
    capture.stopping=False
    capture.error=None
    reads=[]
    capture._snapshot=lambda **_:reads.append(1)
    clock=FakeClock()
    capture.set_dispatch_deadline(clock.now+dispatch_delay if dispatch_delay is not None else None)
    monkeypatch.setattr('vd.vulkan_capture.time.monotonic',clock.monotonic)
    monkeypatch.setattr('vd.vulkan_capture.time.sleep',clock.sleep)
    assert capture.next(after=1,timeout=.020) is None
    assert clock.sleeps
    if dispatch_delay==.020:
        assert len(reads)>100
        assert max(clock.sleeps)<=.00075
    elif dispatch_delay==.050:
        assert len(reads)<=29
        assert max(clock.sleeps)<=.00075
    else:
        assert len(reads)<=12
        assert max(clock.sleeps)==.002


@pytest.mark.parametrize('handoff_delay', [0, .002, .006])
def test_vulkan_capture_wait_keeps_absolute_dispatch_deadline(monkeypatch, handoff_delay):
    capture = VulkanCapture.__new__(VulkanCapture)
    capture.stopping = False
    capture.error = None
    clock = FakeClock()
    read_deadlines = []
    capture._snapshot = lambda *, after, deadline: read_deadlines.append(deadline)
    monkeypatch.setattr('vd.vulkan_capture.time.monotonic', clock.monotonic)
    monkeypatch.setattr('vd.vulkan_capture.time.sleep', clock.sleep)

    timeout = .003
    press_at = clock.now + timeout
    capture.set_dispatch_deadline(press_at)
    clock.now += handoff_delay
    entered_at = clock.now

    assert capture.next(after=1, timeout=timeout) is None
    assert clock.now == pytest.approx(max(entered_at, press_at), abs=.000004)
    assert set(read_deadlines) == {press_at}


@pytest.mark.parametrize('case', [
    'unreserved', 'reserved', 'new_source', 'late_wake', 'late_expired', 'late_new_source',
])
def test_vulkan_conversion_does_not_cross_reserved_dispatch_deadline(monkeypatch,tmp_path,case):
    from vd.dispatch import capture_dispatch_deadline, dispatch
    from vd.engine import Engine
    from vd.motion import Motion
    from vd.vision import Arc
    from test_vulkan_capture_source import write_snapshot

    shm = tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm,capture_count=1,capture_ts_ns=9_968_010_000,epoch=10)
    clock = FakeClock()
    monkeypatch.setattr('vd.vulkan_capture.time.monotonic',clock.monotonic)
    monkeypatch.setattr('vd.vulkan_capture.time.sleep',clock.sleep)
    with VulkanCapture(shm_path=shm) as capture:
        old = capture.next(timeout=.02)
        engine = Engine(lead_seconds=0)
        engine.active = True
        engine.last_timestamp = old.media_time
        target = Arc(40,10)
        phase = 45-300*.03266
        engine.planner.begin(target,phase)
        engine.motion.estimate = Motion(old.media_time,phase,300,0,0,old.media_time,4)
        plan = engine.planner.update(engine.motion.estimate,frame_at=old.media_time,now=clock.now)
        assert plan.press_at == pytest.approx(10.00067)
        new_source = case in ('new_source', 'late_new_source')
        new_epoch = 20 if new_source else 10
        write_snapshot(shm,capture_count=2,capture_ts_ns=9_986_620_000,epoch=new_epoch)
        convert = capture._to_bgr
        conversions = []

        def delayed_conversion(snapshot):
            conversions.append(snapshot['count'])
            clock.now += .006529
            return convert(snapshot)

        capture._to_bgr = delayed_conversion
        valid_until = min(plan.latest_press_at, plan.valid_until, capture_dispatch_deadline(engine,old))
        if case=='unreserved':
            valid_until = None
        elif case=='late_expired':
            valid_until = plan.press_at + .0002
        capture.set_dispatch_deadline(plan.press_at,defer_conversion_until=valid_until)
        if case.startswith('late_'):
            snapshot = capture._snapshot

            def late_snapshot(**kwargs):
                result = snapshot(**kwargs)
                clock.now = plan.press_at + .00034
                return result

            capture._snapshot = late_snapshot
        new = capture.next(after=old.sequence,timeout=plan.press_at-clock.now)

        if new_source:
            assert new.source_epoch != old.source_epoch and conversions == [2]
            assert not capture.prediction_current(old)
            assert dispatch(engine,capture,old.sequence,clock=clock.monotonic) is None
            return
        if case in ('reserved','late_wake'):
            assert new is None and capture.latest is old and conversions == []
        else:
            assert new.sequence == 2 and conversions == [2]
        if case=='late_expired':
            return
        assert dispatch(engine,capture,capture.latest.sequence,clock=clock.monotonic,
                        predicted_only=True) is plan
        claim = engine.take_events()[-1]
        expected_delay = {'reserved':0,'late_wake':.00034}.get(case,.00587)
        assert claim['at']-plan.press_at == pytest.approx(expected_delay,abs=.00002)
        if case in ('reserved','late_wake'):
            capture.set_dispatch_deadline(None)
            assert capture.next(after=old.sequence,timeout=.02).sequence == 2
            assert conversions == [2]


def test_busy_publication_keeps_timer_but_never_bypasses_source_identity(tmp_path):
    import struct
    from vd.dispatch import dispatch
    from vd.engine import Engine
    from vd.motion import Motion
    from vd.vision import Arc
    from test_vulkan_capture_source import write_snapshot
    shm=tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm,capture_ts_ns=1_000_000_000,epoch=10)
    with VulkanCapture(shm_path=shm) as capture:
        frame=capture.next(timeout=.02)
        engine=Engine(lead_seconds=0)
        engine.planner.begin(Arc(40,10),45)
        plan=engine.planner.update(Motion(1,45,900,.1,2,1,10),frame_at=1,now=1)
        data=bytearray(shm.read_bytes())
        struct.pack_into('=I',data,20,3)
        shm.write_bytes(data)
        assert capture.prediction_busy()
        assert dispatch(engine,capture,frame.sequence,clock=lambda:1.) is None
        assert engine.reason=='CAPTURE_WRITING'
        assert engine.planner.current is plan
        write_snapshot(shm,capture_ts_ns=1_000_000_000,epoch=20)
        assert not capture.prediction_busy()
        assert dispatch(engine,capture,frame.sequence,clock=lambda:1.) is None
        assert engine.reason=='NEW_FRAME_PENDING'
        assert not engine.planner.fired
