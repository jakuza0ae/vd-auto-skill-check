import threading
import time

import cv2
import numpy as np
import pytest

from test_updated_skillcheck import updated_frame
from test_vulkan_capture_source import write_snapshot
from vd.capture import Frame
from vd.runtime import run_session
from vd.vision import Detector, Measurement
from vd.vulkan_capture import VulkanCapture


class _Proc:
    @staticmethod
    def poll():
        return None


class _ScaledCapture:
    def __init__(self, **_):
        self.ui_scale = 1.0
        self.roi = (800, 420, 320, 240)
        self.cv = threading.Condition()
        self.proc = _Proc()
        self.stopping = False
        self.error = None
        self.latest = None
        self.sent = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stopping = True

    def next(self, after=-1, timeout=1.0):
        if self.sent:
            time.sleep(min(timeout, 0.001))
            return None
        self.sent = True
        now = time.monotonic()
        frame = Frame(
            0, np.zeros((240, 320, 3), dtype=np.uint8), now, now, now,
            "test", False, None, "vulkan-test", source_size=(1600, 878),
        )
        with self.cv:
            self.latest = frame
        return frame


@pytest.mark.parametrize('scale, offset', [(1., (0, 0)), (1.25, (32, -8))])
def test_runtime_passes_capture_geometry_to_detector(monkeypatch, tmp_path, scale, offset):
    seen = []

    class Capture(_ScaledCapture):
        def __init__(self, **options):
            super().__init__(**options)
            self.ui_scale = scale
            self.detector_roi_offset = offset

    class _Detector:
        def __init__(self, *, roi_offset=(0, 0), ui_scale, require_prompt):
            self.roi_offset = roi_offset
            seen.append((ui_scale, roi_offset))
            assert require_prompt is True

        def measure(self, image, timestamp, *, center_hint=None):
            return Measurement(timestamp, None, 0.0, None, None, (), "NO_PROMPT")

    monkeypatch.setattr("vd.runtime.PortalCapture", Capture)
    monkeypatch.setattr("vd.runtime.Detector", _Detector)

    run_session(
        seconds=0.01, synthetic=False, fps=60, directory=tmp_path / "runtime-scale",
        lead_seconds=0.035, lead_uncertainty=0.020, recording=False,
        capture_source="vulkan", video_recording=False,
    )

    assert seen == [(scale, offset)]


@pytest.mark.parametrize('center_y, expected', [(165., 'OK'), (172., 'RING_OUTSIDE_ROI')])
def test_scaled_vulkan_uses_full_native_capture_without_accepting_clipped_rings(
        tmp_path, center_y, expected):
    scale = 1.25
    transform = np.array([[scale, 0, 128-122*scale],
                          [0, scale, center_y-106.5*scale]], np.float32)
    source = cv2.warpAffine(updated_frame(), transform, (256, 256),
                            borderValue=(18, 21, 25))
    bgra = cv2.cvtColor(source, cv2.COLOR_BGR2BGRA)
    shm = tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm, roi=(672, 311, 256, 256), raw=bgra.tobytes())

    with VulkanCapture(shm_path=shm) as capture:
        cropped = capture.next(timeout=.01).image
    with VulkanCapture(shm_path=shm, ui_scale=scale) as capture:
        frame = capture.next(timeout=.01)
        detector = Detector(ui_scale=capture.ui_scale, roi_offset=capture.detector_roi_offset)
        measured = detector.measure(frame.image, frame.media_time)

    assert Detector(ui_scale=scale).measure(cropped, frame.media_time).reason == 'RING_OUTSIDE_ROI'
    np.testing.assert_array_equal(frame.image, source)
    assert capture.physical_roi == (672, 311, 256, 256)
    assert measured.reason == expected
    if expected == 'OK':
        assert measured.center == pytest.approx((128, center_y), abs=1)
        assert measured.great.center == pytest.approx(158.5, abs=2)
        assert len(measured.candidates) == 1
        assert measured.candidates[0].angle == pytest.approx(152.1, abs=2)
    else:
        assert measured.great is None


def test_nondefault_scale_rejects_incomplete_native_crop(tmp_path):
    shm = tmp_path/'vd_layer_shm.dat'
    write_snapshot(shm, roi=(672, 319, 256, 240))
    with VulkanCapture(shm_path=shm, ui_scale=1.25) as capture:
        with pytest.raises(RuntimeError, match='full 256x256'):
            capture.next(timeout=.01)
