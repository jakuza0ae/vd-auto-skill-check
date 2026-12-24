import math
from statistics import median

import pytest

from vd.motion import MotionTracker
from vd.vision import Needle


def candidate(angle):
    return (Needle(angle,80,.9,30,2),)


def test_two_frames_produce_early_speed_for_fast_check():
    tracker=MotionTracker()
    assert tracker.update(1.0,candidate(30)) is None
    estimate=tracker.update(1.017,candidate(48))
    assert estimate is not None
    assert 1000<estimate.speed<1100
    assert estimate.samples==2
    assert estimate.speed_scatter>0


@pytest.mark.parametrize('span',[.0125,1/30])
def test_early_fit_rejects_speed_above_the_limit_and_pixel_error(span):
    tracker=MotionTracker()
    assert tracker.update(1.0,candidate(30)) is None
    assert tracker.update(1.0+span,candidate(30+1900*span)) is None
    assert tracker.reason=='MEASURING_MOTION'


def test_two_frames_of_small_pixel_jitter_do_not_create_a_speed_estimate():
    tracker=MotionTracker()
    assert tracker.update(1.0,candidate(131.36)) is None
    assert tracker.update(1.033,candidate(133.20)) is None

    estimate=tracker.update(1.067,candidate(139.0))

    assert estimate is not None
    assert estimate.speed>100


def test_fitted_motion_requires_more_than_four_degrees_of_total_travel():
    tracker=MotionTracker()
    estimates=[tracker.update(1+i*.02,candidate(angle)) for i,angle in enumerate(
        (131.0,132.0,133.0,133.5))]

    assert estimates[-1] is None
    assert tracker.reason=='MEASURING_MOTION'


def test_speed_jump_discards_old_fit_and_reacquires_frenzy_speed():
    tracker=MotionTracker()
    for i,angle in enumerate((0,6,12,18)):
        estimate=tracker.update(1+i*.02,candidate(angle))
    assert estimate is not None
    assert abs(estimate.speed-300)<1

    # The next check accelerates sharply. Do not return a fresh-looking plan
    # based on the old speed while treating the new angle as an outlier.
    assert tracker.update(1.08,candidate(44)) is None
    estimate=tracker.update(1.10,candidate(70))

    assert estimate is not None
    assert 1200<=estimate.speed<=1400


@pytest.mark.parametrize(('gap', 'travel'), [(.045, 60), (.135, 220)])
def test_reacquisition_keeps_a_physically_possible_wrap(gap, travel):
    tracker = MotionTracker()
    tracker.update(1., candidate(350))
    tracker.reset_fit()

    tracker.update(1.+gap, candidate((350+travel)%360))
    estimate = tracker.update(1.02+gap, candidate((350+travel+24)%360))

    assert estimate.phase == pytest.approx(350+travel+24)
    assert estimate.speed == pytest.approx(1200)


def test_cached_slopes_match_current_window_after_eviction_and_reset():
    tracker=MotionTracker()
    timestamps=[1+i/330 for i in range(85)]
    timestamps+=[1.26+i/165 for i in range(21)]
    for origin in (0, 1):
        points=[]
        for i,timestamp in enumerate(timestamps):
            at=origin+timestamp
            elapsed=timestamp-timestamps[0]
            angle=20+800*elapsed+.2*math.sin(i)
            motion=tracker.update(at,candidate(angle))
            points.append((at,angle))
            recent=[point for point in points if at-point[0]<=tracker.window][-64:]
            if elapsed<.041:
                continue
            assert tracker.reason=='MEASURED'
            slopes=[(right_angle-left_angle)/(right_at-left_at)
                    for index,(left_at,left_angle) in enumerate(recent)
                    for right_at,right_angle in recent[index+1:]
                    if right_at-left_at>=.025]
            speed=median(slopes)
            assert motion.speed==pytest.approx(speed,abs=1e-8)
            assert motion.speed_scatter==pytest.approx(
                1.4826*median(abs(slope-speed) for slope in slopes),abs=1e-8)
            assert motion.samples==len(recent)
        tracker.reset()
