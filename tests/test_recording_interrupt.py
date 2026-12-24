import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from vd.recording import Recorder, read_recording


def test_legacy_recording_reads_unicode_image_path(tmp_path):
    images = tmp_path / 'frames'
    images.mkdir()
    image = np.full((12, 12, 3), (31, 97, 153), dtype=np.uint8)
    ok, encoded = cv2.imencode('.png', image)
    assert ok
    (images / 'кадр.png').write_bytes(encoded.tobytes())
    (tmp_path / 'manifest.json').write_text('{"format":"vd-roi-v1"}')
    (tmp_path / 'frames.jsonl').write_text(json.dumps({'image': 'frames/кадр.png'}) + '\n')

    [(row, decoded)] = read_recording(tmp_path)

    assert row['image'] == 'frames/кадр.png'
    np.testing.assert_array_equal(decoded, image)


def test_video_encoder_starts_without_unix_process_priority(monkeypatch, tmp_path):
    monkeypatch.delattr('vd.recording.os.setpriority', raising=False)
    recorder = Recorder.__new__(Recorder)
    recorder.directory = tmp_path
    recorder.ffmpeg = 'ffmpeg'
    recorder.video_codec = 'libx264'
    recorder.metadata = {'requested_fps': 120}
    process = SimpleNamespace(pid=1)
    monkeypatch.setattr('vd.recording.subprocess.Popen', lambda *args, **kwargs: process)

    assert recorder._start_encoder(np.zeros((32, 64, 3), dtype=np.uint8)) == (process, (32, 64))
    assert recorder.metadata['video_nominal_fps'] == 120


def test_ctrl_c_marks_recording_partial_and_returns_quickly(tmp_path):
    recorder = Recorder(tmp_path / "interrupt", metadata={"requested_fps": 60}, capacity=4)
    frame = type("Frame", (), {"sequence": 0, "media_time": 0.0,
                               "received_time": 0.0, "consumed_time": 0.0,
                               "timestamp_kind": "test", "pts_ns": 0,
                               "negotiated_caps": "test", "synthetic": True,
                               "image": np.zeros((240, 320, 3), dtype=np.uint8)})()
    recorder.submit(frame, decision_time=0.0, held=False, state={}, events=[])

    started = time.monotonic()
    recorder.__exit__(KeyboardInterrupt, KeyboardInterrupt(), None)

    assert time.monotonic() - started < 1.0
    manifest = json.loads((tmp_path / "interrupt" / "manifest.json").read_text())
    assert manifest["interrupted"] is True
    assert manifest["complete"] is False


def test_event_evicts_video_when_recording_queue_is_full():
    import queue
    from vd.recording import Recorder
    recorder=Recorder.__new__(Recorder)
    recorder.closed=False
    recorder.error=None
    recorder.dropped=0
    recorder.events_dropped=0
    recorder.queue=queue.Queue(maxsize=1)
    recorder.queue.put_nowait((object(),{'sequence':1}))
    recorder.event({'kind':'KEYDOWN'})
    image,row=recorder.queue.get_nowait()
    assert image is None
    assert row['kind']=='KEYDOWN'
    assert recorder.dropped==1
    assert recorder.events_dropped==0


def test_event_uses_space_freed_between_queue_attempts():
    import queue

    class DrainingQueue(queue.Queue):
        def put_nowait(self, item):
            try:
                super().put_nowait(item)
            except queue.Full:
                self.get_nowait()
                raise

    recorder = Recorder.__new__(Recorder)
    recorder.closed = False
    recorder.error = None
    recorder.dropped = 0
    recorder.events_dropped = 0
    recorder.queue = DrainingQueue(maxsize=1)
    recorder.queue.put_nowait((None, {'kind': 'BEGIN'}))
    recorder.event({'kind': 'KEYDOWN'})

    assert recorder.queue.get_nowait() == (None, {'kind': 'KEYDOWN'})
    assert recorder.events_dropped == recorder.dropped == 0


def test_events_only_recording_skips_frame_copy_and_video_encoder(tmp_path, monkeypatch):
    class Frame:
        sequence = 1
        media_time = 1.0
        received_time = 1.0
        consumed_time = 1.0
        timestamp_kind = "test"
        pts_ns = 1
        negotiated_caps = "test"
        synthetic = False

        @property
        def image(self):
            raise AssertionError("events-only recording must not copy frame pixels")

    monkeypatch.setattr("vd.recording._ffmpeg_encoder",
                        lambda: pytest.fail("events-only mode must not probe FFmpeg"))
    recorder = Recorder(tmp_path / "events-only",
                        metadata={"requested_fps": 60}, record_video=False)
    assert recorder.submit(Frame(), decision_time=1.1, held=True, state={}, events=[])
    recorder.event({"kind": "KEYDOWN", "generation": 1})
    recorder.close()

    manifest = json.loads((tmp_path / "events-only" / "manifest.json").read_text())
    events = [json.loads(line) for line in
              (tmp_path / "events-only" / "events.jsonl").read_text().splitlines()]
    assert manifest["video_recorded"] is False
    assert manifest["frames_written"] == 1
    rows=[json.loads(line) for line in (tmp_path/"events-only"/"frames.jsonl").read_text().splitlines()]
    assert len(rows)==1 and rows[0]["sequence"]==1
    assert rows[0]["state"]=={}
    assert manifest["events_written"] == 1
    assert events == [{"kind": "KEYDOWN", "generation": 1}]
    with pytest.raises(ValueError, match="events-only recording"):
        list(read_recording(tmp_path / "events-only"))


@pytest.mark.parametrize('stage', ['write', 'finish'])
def test_encoder_failure_keeps_frame_metadata_and_keydown(tmp_path, monkeypatch, stage):
    from vd.capture import Frame

    failed = threading.Event()
    original_disable = Recorder._disable_video

    def notify_failure(self, *args):
        original_disable(self, *args)
        failed.set()

    class Encoder:
        def __init__(self):
            self.stdin = self
            self.writes = 0

        def write(self, _):
            self.writes += 1
            if stage == 'write' and self.writes == 2:
                raise BrokenPipeError('Encoder lost its input')

        def close(self):
            pass

        def poll(self):
            return 7

        def wait(self, *, timeout):
            return 7

    encoder = Encoder()
    starts = []

    def start(_, image, *, stderr):
        starts.append(image.shape)
        stderr.write(b'encoder diagnostic\n')
        return encoder, image.shape[:2]

    monkeypatch.setattr('vd.recording._ffmpeg_encoder', lambda: ('unused', 'libx264'))
    monkeypatch.setattr(Recorder, '_start_encoder', start)
    monkeypatch.setattr(Recorder, '_disable_video', notify_failure)
    image = np.zeros((32, 64, 3), dtype=np.uint8)
    directory = tmp_path/'video-failed'
    with Recorder(directory, metadata={'requested_fps': 60}) as recorder:
        recorder.event({'kind': 'BEGIN'})
        for sequence in (1, 2):
            frame = Frame(sequence, image, 1., 1., 1., 'test', False, None, '')
            assert recorder.submit(frame, decision_time=1.1, held=True, state={}, events=[])
        if stage == 'write':
            assert failed.wait(timeout=2)
        frame = Frame(3, None if stage == 'write' else image, 1., 1., 1., 'test', False, None, '')
        assert recorder.submit(frame, decision_time=1.2, held=True, state={}, events=[])
        recorder.event({'kind': 'KEYDOWN'})

    assert starts == [image.shape]
    manifest = json.loads((directory/'manifest.json').read_text())
    assert manifest['writer_complete'] and manifest['writer_error'] is None
    assert not manifest['complete'] and not manifest['video_recorded']
    assert manifest['video'] is None
    assert 'encoder diagnostic' in manifest['video_error']
    rows = [json.loads(line) for line in (directory/'frames.jsonl').read_text().splitlines()]
    assert [row['sequence'] for row in rows] == [1, 2, 3]
    assert [row.get('video_frame') for row in rows] == ([0, None, None] if stage == 'write' else [0, 1, 2])
    events = [json.loads(line) for line in (directory/'events.jsonl').read_text().splitlines()]
    assert [event['kind'] for event in events] == ['BEGIN', 'KEYDOWN']
    with pytest.raises(ValueError, match='Recording video unavailable'):
        list(read_recording(directory))


def test_invalid_json_still_reports_a_writer_failure(tmp_path):
    directory = tmp_path/'json-failed'
    recorder = Recorder(directory, metadata={}, record_video=False)
    recorder.event({'kind': 'INVALID', 'at': float('nan')})

    with pytest.raises(RuntimeError, match='Recorder failed'):
        recorder.close()

    manifest = json.loads((directory/'manifest.json').read_text())
    assert not manifest['writer_complete']
    assert manifest['writer_error'] and manifest['video_error'] is None


def test_unresponsive_encoder_is_killed_and_pending_events_are_written(tmp_path, monkeypatch):
    from vd.capture import Frame

    processes = []

    def start(_, image, *, stderr):
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                                stdin=subprocess.PIPE, stderr=stderr)
        processes.append(proc)
        return proc, image.shape[:2]

    monkeypatch.setattr('vd.recording._ffmpeg_encoder', lambda: ('stub', 'libx264'))
    monkeypatch.setattr(Recorder, '_start_encoder', start)
    directory = tmp_path/'unresponsive-encoder'
    recorder = Recorder(directory, metadata={})
    image = np.zeros((240, 320, 3), dtype=np.uint8)
    recorder.event({'kind': 'BEGIN'})
    frame = Frame(1, image, 1., 1., 1., 'test', False, None, '')
    assert recorder.submit(frame, decision_time=1.1, held=True, state={}, events=[])
    recorder.event({'kind': 'KEYDOWN'})

    try:
        deadline = time.monotonic()+3
        while recorder.events_written < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        assert recorder.events_written == 2
        assert len(processes) == 1 and processes[0].poll() is not None
        assert recorder.thread.is_alive()
        recorder.event({'kind': 'END'})
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
        recorder.close()

    manifest = json.loads((directory/'manifest.json').read_text())
    assert manifest['writer_complete'] and not manifest['complete']
    assert manifest['frames_written'] == 1 and manifest['events_written'] == 3
    assert 'Video encoder pipe stalled' in manifest['video_error']
    assert manifest['writer_error'] is None


def test_ctrl_c_drains_pending_telemetry_rows_and_events(tmp_path, monkeypatch):
    release_writer = threading.Event()
    write = Recorder._write

    def delayed_write(self):
        if release_writer.wait(timeout=2):
            write(self)

    monkeypatch.setattr(Recorder, '_write', delayed_write)
    recorder = Recorder(tmp_path/'drain', metadata={}, capacity=20, record_video=False)
    join = recorder.thread.join

    def release_and_join(timeout):
        release_writer.set()
        join(timeout)

    monkeypatch.setattr(recorder.thread, 'join', release_and_join)
    frame_fields = dict(media_time=1., received_time=1., consumed_time=1.,
                        timestamp_kind='test', pts_ns=None, negotiated_caps='', synthetic=True)
    for sequence in range(12):
        assert recorder.submit(SimpleNamespace(sequence=sequence, **frame_fields),
                               decision_time=1., held=True, state={}, events=[])
    recorder.event({'kind': 'END'})
    recorder.close(interrupted=True)

    manifest = json.loads((recorder.directory/'manifest.json').read_text())
    assert manifest['writer_complete'] is True
    assert manifest['complete'] is False
    assert manifest['frames_written'] == 12
    assert manifest['events_written'] == 1


def test_manifest_retains_configuration_before_a_session_can_be_force_stopped(tmp_path):
    recorder=Recorder(tmp_path/'durable',metadata={'lead_seconds':.004},record_video=False)
    try:
        metadata=json.loads((tmp_path/'durable'/'manifest.json').read_text())
        assert metadata['lead_seconds']==.004
        assert metadata['source_sha256']
        assert metadata['recording_state']=='started'
        assert metadata['complete'] is False
    finally:
        recorder.close()
    metadata=json.loads((tmp_path/'durable'/'manifest.json').read_text())
    assert metadata['recording_state']=='closed'
    assert metadata['complete'] is True


@pytest.mark.parametrize('full_pipe', [False, True])
def test_recorded_session_keeps_claiming_when_console_cannot_drain(tmp_path, full_pipe):
    # Use a real anonymous pipe so an uncancelled write would also keep the
    # child alive at shutdown if it owned Python's buffered stdout lock.
    if full_pipe and os.name != 'posix':
        pytest.skip('uses a blocking POSIX console pipe')
    replay_script = """
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import sys
import threading

from vd import runtime
from vd.capture import Frame
from vd.vision import Arc, Measurement, Needle

clock = SimpleNamespace(now=1.)
def tick():
    clock.now += .000001
    return clock.now
def sleep(seconds):
    clock.now += max(0., seconds)
runtime.time = SimpleNamespace(monotonic=tick, perf_counter=tick,
                               process_time=lambda: 0., sleep=sleep)

class Capture:
    cv = threading.Condition()
    stopping = False
    error = latest = None
    proc = SimpleNamespace(poll=lambda: None)
    image = SimpleNamespace(shape=(240, 320, 3))
    def next(self, after=-1, timeout=1.):
        timestamp = 1.+(after+1)*.020
        if timestamp > clock.now+timeout:
            sleep(timeout)
            return None
        clock.now = max(clock.now, timestamp)
        self.latest = Frame(after+1, self.image, timestamp, clock.now, clock.now,
                            'test_clock', False, None, '')
        return self.latest

class Detector:
    roi_offset = (0, 0)
    def __init__(self, **_):
        pass
    def measure(self, image, timestamp, *, center_hint):
        period = (timestamp-1.+.000001) % .4
        if period >= .15:
            return Measurement(timestamp, None, 0., None, None, (), 'NO_PROMPT')
        return Measurement(timestamp,(160,120),1.,Arc(60,10),None,
                           (Needle(20+period*500,80,1,40,2),),'OK')

runtime.Detector = Detector
runtime.run_session(seconds=.7, synthetic=False, fps=50, directory=Path(sys.argv[1]),
                    lead_seconds=0, lead_uncertainty=0, video_recording=False,
                    capture_factory=lambda: nullcontext(Capture()))
"""
    recording = tmp_path/'console-test'
    cmd = [sys.executable, '-c', replay_script, str(recording)]
    if full_pipe:
        read_fd, write_fd = os.pipe()
        try:
            os.set_blocking(write_fd, False)
            try:
                while True:
                    os.write(write_fd, b' ' * 512)
            except BlockingIOError:
                pass
            os.set_blocking(write_fd, True)
            subprocess.run(cmd, stdout=write_fd, capture_output=False, check=True, timeout=6)
        finally:
            os.close(write_fd)
            os.close(read_fd)
    else:
        completed = subprocess.run(cmd, capture_output=True, check=True, timeout=6, text=True)

    manifest = json.loads((recording/'manifest.json').read_text())
    events = [json.loads(row) for row in (recording/'events.jsonl').read_text().splitlines()]
    assert len([row for row in events if row['kind']=='PRESS_CLAIM']) == 2
    assert manifest['writer_complete']
    console = manifest['performance']['console_events']
    assert console['stalled'] is full_pipe
    if full_pipe:
        assert console['pending'] == len(events)
        assert console['written'] == 0
    else:
        printed = [json.loads(row) for row in completed.stdout.splitlines()]
        assert printed == events
        assert console['pending'] == console['dropped'] == 0
