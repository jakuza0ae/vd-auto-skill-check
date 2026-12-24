import threading
from queue import Queue
from types import SimpleNamespace
import time

import pytest

from vd import input as vd_input
from vd.input_state import InputDeadlineMissed, InputPulseBusy


class FakeUInput:
    def __init__(self):
        self.events = []
        self.released = threading.Event()

    def write(self, event_type, code, value):
        self.events.append((event_type, code, value))

    def syn(self):
        if self.events and self.events[-1][2] == 0:
            self.released.set()

    def close(self):
        pass


def test_space_output_sends_short_press_then_release(monkeypatch):
    fake = FakeUInput()
    monkeypatch.setattr(vd_input.evdev, 'UInput', lambda *a, **k: fake)
    output = vd_input.SpaceOutput(pulse_seconds=.01)
    result = output.pulse()
    assert result.syn_completed_at >= result.requested_at
    assert fake.events == [(vd_input.e.EV_KEY, vd_input.e.KEY_SPACE, 1)]
    assert fake.released.wait(.5)
    assert fake.events[-1] == (vd_input.e.EV_KEY, vd_input.e.KEY_SPACE, 0)
    output.close()


def test_close_releases_space_if_timer_has_not_fired(monkeypatch):
    fake = FakeUInput()
    monkeypatch.setattr(vd_input.evdev, 'UInput', lambda *a, **k: fake)
    output = vd_input.SpaceOutput(pulse_seconds=.1)
    output.pulse()
    with pytest.raises(InputPulseBusy, match='not been released'):
        output.pulse()
    output.close()
    assert fake.events[-1] == (vd_input.e.EV_KEY, vd_input.e.KEY_SPACE, 0)


def test_space_output_checks_deadline_before_writing(monkeypatch):
    fake = FakeUInput()
    monkeypatch.setattr(vd_input.evdev, 'UInput', lambda *a, **k: fake)
    with vd_input.SpaceOutput() as output:
        with pytest.raises(InputDeadlineMissed):
            output.pulse_before(time.monotonic() - .001)
        assert not output.pressed
        assert not fake.events


@pytest.mark.parametrize('release_delay', [0., .004])
def test_overdue_release_runs_before_next_keydown_and_rechecks_deadline(monkeypatch, release_delay):
    clock = SimpleNamespace(now=1.)
    timers = []

    class Timer:
        def __init__(self, _seconds, callback, args):
            self.cancelled = False
            self.run = lambda: callback(*args)
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    class Device(FakeUInput):
        def syn(self):
            if self.events[-1][2] == 0:
                clock.now += release_delay
            super().syn()

    fake = Device()
    monkeypatch.setattr(vd_input.evdev, 'UInput', lambda *a, **k: fake)
    monkeypatch.setattr(vd_input, 'threading', SimpleNamespace(Lock=threading.Lock, Timer=Timer))
    monkeypatch.setattr(vd_input, 'time', SimpleNamespace(monotonic=lambda:clock.now))
    with vd_input.SpaceOutput() as output:
        output.pulse()
        old_timer = timers[0]
        clock.now = 1.034
        with pytest.raises(InputPulseBusy):
            output.pulse_before(1.035)
        assert not old_timer.cancelled
        assert [row[2] for row in fake.events] == [1]

        clock.now = 1.043678
        if release_delay:
            with pytest.raises(InputDeadlineMissed):
                output.pulse_before(1.047)
        else:
            assert output.pulse_before(1.047).requested_at == clock.now
        assert old_timer.cancelled
        old_timer.run()  # An already-started callback can outlive cancel().
        assert [row[2] for row in fake.events] == ([1, 0] if release_delay else [1, 0, 1])
    assert not output.pressed
    assert [row[2] for row in fake.events] == ([1, 0] if release_delay else [1, 0, 1, 0])


@pytest.mark.parametrize('failure', [OSError, KeyboardInterrupt])
def test_space_cleanup_releases_key_written_before_failed_sync(monkeypatch, failure):
    class Device(FakeUInput):
        def syn(self):
            if self.events[-1][2] == 1:
                raise failure('keydown sync interrupted')
            super().syn()

    fake = Device()
    monkeypatch.setattr(vd_input.evdev, 'UInput', lambda *a, **k: fake)
    with pytest.raises(failure), vd_input.SpaceOutput() as output:
        output.pulse()

    assert [row[2] for row in fake.events] == [1, 0]
    assert not output.pressed


def test_mouse_monitor_combines_buttons_without_grabbing(monkeypatch):
    opened = []

    class FakeDevice:
        def __init__(self, path):
            self.path = path
            self.events = Queue()
            opened.append(self)

        def capabilities(self):
            return {vd_input.e.EV_KEY: [vd_input.e.BTN_LEFT]}

        def active_keys(self):
            if self.path == '/dev/detached':
                raise OSError('Detached while polling initial state')
            return []

        def read_loop(self):
            while True:
                event = self.events.get()
                if event is None:
                    return
                yield event

        def close(self):
            self.events.put(None)

    monkeypatch.setattr(vd_input.evdev, 'list_devices',
                        lambda: ['/dev/fake0', '/dev/detached', '/dev/fake1'])
    monkeypatch.setattr(vd_input.evdev, 'InputDevice', FakeDevice)
    monitor = vd_input.MouseMonitor()
    first, second = monitor.devices

    def send(device, value):
        device.events.put(SimpleNamespace(type=vd_input.e.EV_KEY,
                                         code=vd_input.e.BTN_LEFT, value=value))

    def wait_for(held):
        deadline = time.monotonic() + .5
        while time.monotonic() < deadline:
            if monitor.snapshot().held is held:
                return
            time.sleep(.005)
        pytest.fail(f'mouse held state did not become {held}')

    send(first, 1)
    wait_for(True)
    send(first, 0)
    wait_for(False)
    send(first, 1)
    send(second, 1)
    wait_for(True)
    send(first, 0)
    wait_for(True)
    monitor.close()
    assert opened == [first, opened[1], second]
    assert opened[1].path == '/dev/detached' and opened[1].events.get_nowait() is None


@pytest.mark.parametrize('resynced_held', [False, True])
def test_mouse_monitor_resyncs_kernel_button_state_after_event_loss(resynced_held):
    codes = vd_input.e
    monitor = vd_input.MouseMonitor.__new__(vd_input.MouseMonitor)
    monitor.lock = threading.RLock()
    monitor.stopping = threading.Event()
    monitor.error = None
    monitor.held_by_device = {'mouse': True}
    monitor.desynced = set()
    monitor.hold_epoch = 0

    def batch():
        yield SimpleNamespace(type=codes.EV_SYN, code=codes.SYN_DROPPED)
        assert monitor.snapshot().hold_epoch == 1
        assert not monitor.snapshot().held
        assert not monitor.snapshot().healthy
        yield SimpleNamespace(type=codes.EV_KEY, code=codes.BTN_LEFT, value=1)
        assert not monitor.snapshot().held
        yield SimpleNamespace(type=codes.EV_SYN, code=codes.SYN_REPORT)
        assert monitor.snapshot().held is resynced_held
        assert monitor.snapshot().healthy
        yield SimpleNamespace(type=codes.EV_KEY, code=codes.BTN_LEFT, value=0)
        assert not monitor.snapshot().held

    device = SimpleNamespace(path='mouse', read_loop=batch,
        active_keys=lambda: [codes.BTN_LEFT] if resynced_held else [])
    monitor.devices = [device]
    monitor._read(device)


def test_evdev_snapshot_keeps_release_history_across_repress():
    codes = vd_input.e
    monitor = vd_input.MouseMonitor.__new__(vd_input.MouseMonitor)
    monitor.lock = threading.RLock()
    monitor.stopping = threading.Event()
    monitor.error = None
    monitor.held_by_device = {'a': True, 'b': True}
    monitor.desynced = set()
    monitor.hold_epoch = 0

    def button(value):
        return SimpleNamespace(type=codes.EV_KEY, code=codes.BTN_LEFT, value=value)

    a = SimpleNamespace(path='a', read_loop=lambda: iter([button(0)]))
    b = SimpleNamespace(path='b', read_loop=lambda: iter([button(0), button(1)]))
    monitor.devices = [a, b]

    monitor._read(a)
    assert monitor.snapshot().held and monitor.snapshot().hold_epoch == 0
    monitor._read(b)
    assert monitor.snapshot().held and monitor.snapshot().hold_epoch == 1


@pytest.mark.parametrize('failed_was_held', [False, True])
def test_mouse_read_failure_keeps_other_device_and_disarms_old_hold(failed_was_held):
    monitor = vd_input.MouseMonitor.__new__(vd_input.MouseMonitor)
    monitor.lock = threading.RLock()
    monitor.stopping = threading.Event()
    monitor.error = None
    monitor.held_by_device = {'lost': failed_was_held, 'working': True}
    monitor.desynced = set()
    monitor.hold_epoch = 7

    def disconnect():
        raise OSError('detached test mouse')

    lost = SimpleNamespace(path='lost', read_loop=disconnect)
    working = SimpleNamespace(path='working', read_loop=disconnect)
    monitor.devices = [lost, working]
    monitor._read(lost)
    state = monitor.snapshot()
    assert state.healthy and state.held and state.device == 'working'
    assert state.hold_epoch == 8

    monitor._read(working)
    state = monitor.snapshot()
    assert not state.healthy and not state.held and state.device is None
    assert state.hold_epoch == 9
    assert state.error == 'detached test mouse'
