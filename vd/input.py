"""Linux mouse-state monitor and short Space pulses through evdev/uinput.

This module is only used by explicit ``run`` mode. It does not inspect or
communicate with the game process; mouse state comes from normal input events.
"""
from pathlib import Path
import threading
import time

import evdev
from evdev import ecodes as e

from .input_state import InputDeadlineMissed, InputPulseBusy, Keydown, MouseState


class MouseMonitor:
    def __init__(self):
        self.lock = threading.RLock()
        self.devices = []
        self.held_by_device = {}
        self.hold_epoch = 0
        self.desynced = set()
        self.error = None
        self.stopping = threading.Event()
        self.threads = []
        try:
            for path in evdev.list_devices():
                device = None
                try:
                    device = evdev.InputDevice(path)
                    if e.BTN_LEFT not in device.capabilities().get(e.EV_KEY, []):
                        continue
                    self.held_by_device[path] = e.BTN_LEFT in device.active_keys()
                    self.devices.append(device)
                    device = None
                except OSError:
                    continue
                finally:
                    if device is not None:
                        device.close()
            if not self.devices:
                raise RuntimeError('No readable mouse with a left button was found')
            self.threads = [threading.Thread(target=self._read, args=(device,),
                name='VD-mouse-monitor-'+Path(device.path).name, daemon=True)
                for device in self.devices]
            for thread in self.threads:
                thread.start()
        except BaseException:
            self.close()
            raise

    def _read(self, device):
        needs_resync = False
        try:
            for event in device.read_loop():
                if self.stopping.is_set():
                    break
                if event.type == e.EV_SYN and event.code == e.SYN_DROPPED:
                    needs_resync = True
                    with self.lock:
                        self.desynced.add(device.path)
                        self.held_by_device[device.path] = False
                        self.hold_epoch += 1
                elif needs_resync:
                    if event.type == e.EV_SYN and event.code == e.SYN_REPORT:
                        held = e.BTN_LEFT in device.active_keys()
                        with self.lock:
                            self.held_by_device[device.path] = held
                            self.desynced.remove(device.path)
                        needs_resync = False
                elif event.type == e.EV_KEY and event.code == e.BTN_LEFT and event.value in (0, 1):
                    with self.lock:
                        was_held = self.held_by_device[device.path]
                        self.held_by_device[device.path] = bool(event.value)
                        if was_held and not event.value and not any(self.held_by_device.values()):
                            self.hold_epoch += 1
        except OSError as exc:
            with self.lock:
                if not self.stopping.is_set():
                    self.error = str(exc)
                    self.hold_epoch += 1
                    self.desynced.discard(device.path)
                    self.held_by_device.pop(device.path, None)

    def snapshot(self):
        with self.lock:
            active = self.held_by_device
            return MouseState(any(active.values()), bool(active) and not self.desynced,
                              ','.join(active) or None, self.error, self.hold_epoch)

    def close(self):
        self.stopping.set()
        for device in self.devices:
            device.close()
        self.devices.clear()
        for thread in getattr(self, 'threads', []):
            if thread.is_alive():
                thread.join(timeout=1)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class SpaceOutput:
    def __init__(self, pulse_seconds=.035):
        if not 0.01 <= pulse_seconds <= 0.1:
            raise ValueError('Space pulse must be in [10, 100] ms')
        self.pulse_seconds = pulse_seconds
        self.ui = evdev.UInput({e.EV_KEY: [e.KEY_SPACE]}, name='VD Skill Check Space')
        self.lock = threading.Lock()
        self.error = None
        self.closed = False
        self.pressed = False
        self.release_timer = None
        self.release_at = None

    def _release_now(self):
        if self.release_timer is not None:
            self.release_timer.cancel()
            self.release_timer = None
        self.release_at = None
        self.ui.write(e.EV_KEY, e.KEY_SPACE, 0)
        self.ui.syn()
        self.pressed = False

    def _release(self, release_at):
        with self.lock:
            if self.closed or not self.pressed or self.release_at != release_at:
                return
            try:
                self._release_now()
            except OSError as exc:
                self.error = str(exc)

    def pulse(self):
        return self.pulse_before(float('inf'))

    def pulse_before(self, deadline):
        with self.lock:
            if self.closed:
                raise RuntimeError('Space output is closed')
            if self.pressed:
                if self.release_at is None or time.monotonic() < self.release_at:
                    raise InputPulseBusy('Previous Space pulse has not been released')
                self._release_now()
            requested = time.monotonic()
            if requested > deadline:
                raise InputDeadlineMissed('Space deadline expired before uinput keydown')
            self.pressed = True
            self.ui.write(e.EV_KEY, e.KEY_SPACE, 1)
            self.ui.syn()
            completed = time.monotonic()
            self.release_at = completed + self.pulse_seconds
            self.release_timer = threading.Timer(self.pulse_seconds, self._release, (self.release_at,))
            self.release_timer.daemon = True
            self.release_timer.start()
            return Keydown(requested, completed)

    def close(self):
        with self.lock:
            if not self.closed:
                if self.pressed:
                    try:
                        self._release_now()
                    except OSError as exc:
                        self.error = str(exc)
                self.closed = True
                self.ui.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
