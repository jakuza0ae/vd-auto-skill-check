from vd.calibration import FreezeObserver, LeadEstimator
from vd.motion import Motion
from vd.vision import Arc, Measurement, Needle
import pytest


def test_freeze_can_be_confirmed_before_the_ring_disappears():
    observer = FreezeObserver(
        motion=Motion(at=1.0, phase=20, speed=280, residual=.2,
                     speed_scatter=1, last_motion_at=1.0, samples=9),
        press_at=1.0, frame_at=1.0, great=Arc(35, 12),
    )
    for timestamp, angle, target_visible in ((1.02, 25, True), (1.04, 31, True),
                                              (1.06, 37, True), (1.08, 37.2, False),
                                              (1.11, 37.1, False)):
        observer.feed(Measurement(timestamp, (160, 160), .99,
                                  Arc(35, 12) if target_visible else None,
                                  Arc(48, 40) if target_visible else None,
                                  (Needle(angle, 100, 1, 50, 3),), 'OK'))
    observer.feed(Measurement(1.13, None, 0, None, None, (), 'NO_PROMPT'))

    landing = observer.finish('RING_ENDED')

    assert landing.label == 'CV_GREAT'
    assert landing.eligible
    assert abs(landing.angle - 37.1) < .001


def test_needle_loss_before_a_stable_suffix_stays_unconfirmed():
    observer = FreezeObserver(
        motion=Motion(at=1.0, phase=20, speed=280, residual=.2,
                     speed_scatter=1, last_motion_at=1.0, samples=9),
        press_at=1.0, frame_at=1.0, great=Arc(35, 12),
    )
    observer.feed(Measurement(1.02, (160, 160), .99, Arc(35, 12), Arc(48, 40),
                              (Needle(25, 100, 1, 50, 3),), 'OK'))
    observer.feed(Measurement(1.04, (160, 160), .99, Arc(35, 12), Arc(48, 40), (), 'NO_NEEDLE'))

    landing = observer.finish('RING_ENDED')

    assert landing.label == 'UNCONFIRMED'
    assert not landing.eligible


@pytest.mark.parametrize('shifted',[False,True])
def test_long_gap_only_revokes_a_plateau_if_the_same_ring_continues(shifted):
    great=Arc(96,10)
    observer=FreezeObserver(motion=Motion(1,99,300,.2,3,1,9),press_at=1,
                            frame_at=1,great=great)

    def feed(at,angle,target):
        observer.feed(Measurement(at,(160,120),.98,target,None,
                                  (Needle(angle,100,1,50,3),),'OK'))

    feed(1.02,101,great)
    feed(1.04,101.1,great)
    feed(1.10,240,Arc(236,10) if shifted else great)
    landing=observer.finish('GEOMETRY_CHANGED' if shifted else 'RING_ENDED')

    assert not landing.eligible
    if shifted:
        assert landing.label=='CV_GREAT'
        assert landing.angle==pytest.approx(101.05)
        assert landing.reason=='END_GEOMETRY_CHANGED'
    else:
        assert landing.label=='UNCONFIRMED'


@pytest.mark.parametrize('tracked_white',[False,True])
@pytest.mark.parametrize(('fade_angles','later_angle','expected'),[
    ((82.32,331.05),None,'CV_GREAT'),
    ((83.81,331.05),None,'UNCONFIRMED'),
    ((82.32,331.05),89.0,'UNCONFIRMED'),
])
def test_fading_geometry_retains_only_the_same_stable_needle(fade_angles,later_angle,expected,tracked_white):
    great=Arc(77.10,10.75)
    good=Arc(88.88,42.69)
    observer=FreezeObserver(motion=Motion(1,73,540,.2,3,1,14),press_at=1,
                            frame_at=1,great=great,good=good)

    def feed(at, angles, white=great, source='MEASURED'):
        observer.feed(Measurement(at,(158,120.5),.975,white,good,
            tuple(Needle(angle,100,1,45,3) for angle in angles),'OK',source))

    feed(1.002,(82.25,))
    feed(1.020,(82.35,))
    feed(1.039,(82.30,))
    if tracked_white:
        feed(1.056,fade_angles,great,'TRACKED_NEEDLE_OCCLUSION')
    else:
        feed(1.056,fade_angles,None)
    if later_angle is not None:
        feed(1.073,(later_angle,))
    observer.feed(Measurement(1.09,None,0,None,None,(),'NO_PROMPT'))

    landing=observer.finish('RING_ENDED')
    assert landing.label==expected
    assert not landing.eligible
    if expected=='CV_GREAT':
        assert landing.angle==pytest.approx(82.30)
        assert landing.reason=='AMBIGUOUS_NEEDLE'


def test_lead_estimator_uses_dispatch_delay_without_visual_landing():
    estimator = LeadEstimator(.060, .015)

    assert not estimator.observe_dispatch(at=1.0, dispatch_lag=.004,
                                          physical=True, eligible=True)
    assert estimator.lead == .060
    assert estimator.observe_dispatch(at=2.0, dispatch_lag=.006,
                                      physical=True, eligible=True)
    assert abs(estimator.lead - .005) < 1e-9
    assert abs(estimator.uncertainty - .003) < 1e-9
    assert estimator.reason == 'FRESH_DISPATCH_GROUP'


def test_lead_estimator_does_not_need_confirmed_visual_landing():
    estimator = LeadEstimator(.035, .020)

    assert not estimator.observe_dispatch(at=1.0, dispatch_lag=.003,
                                          physical=True, eligible=True)
    assert estimator.observe_dispatch(at=2.0, dispatch_lag=.005,
                                      physical=True, eligible=True)
    assert abs(estimator.lead - .004) < 1e-9
    assert abs(estimator.uncertainty - .003) < 1e-9


def test_lead_estimator_rejects_inconsistent_dispatch_delays():
    estimator = LeadEstimator(.060, .015)

    assert not estimator.observe_dispatch(at=1.0, dispatch_lag=.004,
                                          physical=True, eligible=True)
    assert not estimator.observe_dispatch(at=2.0, dispatch_lag=.040,
                                          physical=True, eligible=True)
    assert estimator.lead == .060
    assert estimator.reason == 'INCONSISTENT_DISPATCH'


def test_lead_estimator_never_learns_from_nonphysical_replay():
    estimator = LeadEstimator(.035, .020)

    assert not estimator.observe_dispatch(at=1.0, dispatch_lag=.004,
                                          physical=False, eligible=True)
    assert estimator.lead == .035
    assert estimator.reason == 'NONPHYSICAL'


def test_late_clamped_plan_is_not_learned_as_dispatch_delay():
    estimator = LeadEstimator(.035, .020)

    assert not estimator.observe_dispatch(at=1.0, dispatch_lag=.032,
                                          physical=True, eligible=False)
    assert estimator.samples == []
    assert estimator.lead == .035
    assert estimator.reason == 'INELIGIBLE_DISPATCH'


def test_lead_estimator_uncertainty_covers_recent_scheduler_tail():
    estimator = LeadEstimator(.035, .020)
    lags = (.0011, .0004, .0040, .0113)

    for index, lag in enumerate(lags, 1):
        estimator.observe_dispatch(at=float(index), dispatch_lag=lag,
                                   physical=True, eligible=True)

    assert estimator.reason == 'FRESH_DISPATCH_GROUP'
    max_observed_error = max(abs(lag - estimator.lead) for lag in lags)
    assert estimator.uncertainty >= max_observed_error


def test_vulkan_lead_keeps_an_isolated_stall_in_uncertainty():
    estimator = LeadEstimator(0.0, 0.0, center_on_typical=True)
    for at, lag in enumerate((.008, .0002, .0003), 1):
        estimator.observe_dispatch(at=at, dispatch_lag=lag, physical=True)

    assert abs(estimator.lead - .0003) < 1e-9
    assert estimator.uncertainty >= .008 - estimator.lead


def test_expiration_recomputes_from_fresh_samples_and_then_clears_lead():
    estimator = LeadEstimator(0.0, 0.0, center_on_typical=True)
    for at, lag in ((1, .008), (3, .0002), (4, .0004)):
        estimator.observe_dispatch(at=at, dispatch_lag=lag, physical=True)

    assert not estimator.expire(121)
    assert estimator.expire(122)
    assert abs(estimator.lead - .0003) < 1e-9
    assert estimator.uncertainty == .003
    assert estimator.expire(123.5)
    assert estimator.lead == estimator.uncertainty == 0.0
    assert estimator.reason == 'DISPATCH_EXPIRED'
    assert not estimator.expire(124)
