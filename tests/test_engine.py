import pytest

from vd.engine import Engine, VULKAN_SEED_MIN_SPEED
from vd.vision import Arc, Measurement, Needle


def measurement(at, *, prompt=.95, angle=70.0, great=Arc(96, 10)):
    return Measurement(at, (160.0, 162.5), prompt, great, Arc(107, 42),
                       (Needle(angle, 75, .8, 30, 2),), 'OK')


@pytest.mark.parametrize('travel, armed', [(12, False), (52, True), (73, True), (75, False)])
def test_fast_seed_checks_direction_and_speed_bounds(travel, armed):
    engine=Engine(lead_seconds=0, seed_confirmed_motion=True,
                  seed_motion_min_speed=VULKAN_SEED_MIN_SPEED)
    target=Arc(100,10)
    engine.observe(measurement(1.,angle=330.,great=target),now=1.010)
    assert engine.planner.current is None
    engine.observe(measurement(1.04,angle=(330+travel)%360,great=target),now=1.050)
    assert (engine.planner.current is not None)==armed
    if armed:
        assert engine.planner.current.timing_mode=='PREDICTED'


@pytest.mark.parametrize('center, armed', [(39, True), (49, False)])
def test_imminent_fast_seed_needs_fresh_pixels_at_its_deadline(center, armed):
    engine=Engine(lead_seconds=.004, seed_confirmed_motion=True,
                  seed_motion_min_speed=VULKAN_SEED_MIN_SPEED, seed_motion_when_imminent=True)
    target=Arc(center-5,10)
    engine.observe(measurement(1.,angle=330,great=target),now=1.010)
    engine.observe(measurement(1.032,angle=2,great=target),now=1.052)

    assert (engine.planner.current is not None)==armed
    assert len(engine.motion.points)==(2 if armed else 1)
    if armed:
        assert engine.planner.current.press_at==pytest.approx(1.065)


def test_confirming_geometry_keeps_first_unambiguous_needle_for_low_cadence():
    engine = Engine(lead_seconds=0, seed_confirmed_motion=True)
    engine.observe(measurement(1.0, angle=60), now=1.010)
    assert engine.planner.current is None
    engine.observe(measurement(1.04, angle=92), now=1.045)

    plan = engine.planner.current
    assert plan is not None and plan.timing_mode == 'PREDICTED'
    assert plan.target_phase == 101
    assert abs(plan.press_at - 1.05125) < 1e-8


def test_background_arcs_and_needle_do_not_start_a_check_without_prompt():
    engine = Engine()
    engine.observe(measurement(1.0, prompt=.67), now=1.0)
    engine.observe(measurement(1.02, prompt=.70, angle=75), now=1.02)
    assert not engine.active
    assert not any(event['kind'] == 'BEGIN' for event in engine.take_events())


def test_ambiguous_red_candidates_still_get_a_success_attempt():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)

    def ambiguous(at, angle):
        return Measurement(at,(160,162.5),.99,Arc(96,10),Arc(107,42),(
            Needle(angle,80,.9,50,2),Needle(angle+110,78,.9,46,2)), 'OK')

    engine.observe(ambiguous(1.0,70),now=1.0)
    engine.observe(ambiguous(1.02,76),now=1.02)
    engine.observe(ambiguous(1.04,82),now=1.04)

    plan=engine.planner.current
    assert engine.active
    assert plan is not None
    assert plan.target_grade=='GREAT'
    assert engine.poll(plan.press_at+.001) is plan


def test_unique_moving_needle_anchors_target_past_wrap_instead_of_static_red():
    engine = Engine(lead_seconds=0)
    target = Arc(130, 10)
    for index in range(21):
        at = 1 + index*.02
        moving = Needle((330+8*index)%360, 75, .9, 30 if index < 2 else 60, 2)
        static = Needle(91, 80, .9, 40, 2)
        frame = Measurement(at, (160, 162.5), .99, target, None, (static, moving), 'OK')
        engine.observe(frame, now=at)
        assert engine.poll(at) is None

    plan = engine.planner.current
    assert plan.target_phase == 495
    assert plan.press_at == pytest.approx(1.4125)
    assert engine.poll(plan.press_at) is plan


def test_nearby_stationary_candidates_do_not_form_a_moving_pair():
    engine = Engine(lead_seconds=0)
    for at, offset in ((1., 0), (1.02, .2)):
        candidates = (Needle(60+offset, 75, .9, 30, 2),
                      Needle(70+offset, 80, .9, 40, 2))
        frame = Measurement(at, (160, 162.5), .99, Arc(96, 10), None, candidates, 'OK')
        engine.observe(frame, now=at)

    assert engine.motion.unwrap_floor == 70
    assert engine.planner.current is None


def test_visible_check_without_needle_still_gets_one_attempt():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)

    def no_needle(at):
        return Measurement(at,(160,162.5),.99,Arc(96,10),Arc(107,42),(),
                           'NO_LINE_CANDIDATE')

    engine.observe(no_needle(1.0),now=1.0)
    engine.observe(no_needle(1.02),now=1.02)
    for at in (1.08,1.14,1.20,1.26,1.30):
        engine.observe(no_needle(at),now=at)

    assert engine.active
    assert engine.planner.current is None
    engine.observe(no_needle(1.321),now=1.321)
    assert engine.planner.current.timing_mode=='LAST_CHANCE'
    assert engine.poll(1.321) is not None
    assert engine.poll(1.322) is None


def test_small_startup_angle_jitter_does_not_trigger_blind_attempt_before_motion():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    great=Arc(96,10)

    engine.observe(measurement(1.0,angle=70.0,great=great),now=1.0)
    engine.observe(measurement(1.02,angle=70.7,great=great),now=1.02)
    engine.observe(measurement(1.08,angle=71.5,great=great),now=1.08)
    engine.observe(measurement(1.12,angle=71.5,great=great),now=1.12)
    engine.observe(measurement(1.18,angle=71.5,great=great),now=1.18)
    engine.observe(measurement(1.24,angle=71.5,great=great),now=1.24)

    assert engine.planner.current is None

    engine.observe(measurement(1.25,angle=75.5,great=great),now=1.25)
    assert engine.planner.current is None
    engine.observe(measurement(1.27,angle=81.5,great=great),now=1.27)
    assert engine.planner.current is not None
    assert engine.planner.current.timing_mode=='PREDICTED'


def test_visible_check_with_stalled_needle_waits_for_motion():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)

    engine.observe(measurement(1.0,angle=70),now=1.0)
    engine.observe(measurement(1.02,angle=72),now=1.02)
    engine.observe(measurement(1.04,angle=74),now=1.04)
    engine.observe(measurement(1.06,angle=76),now=1.06)
    for at in (1.10,1.14,1.18,1.22):
        engine.observe(measurement(at,angle=76),now=at)
        if at<1.21:
            assert engine.planner.current is None
    assert engine.poll(1.22) is None


def test_releasing_and_reholding_does_not_send_fallback_to_a_visible_frozen_needle():
    engine = Engine(lead_seconds=0, seed_confirmed_motion=True)
    for at, angle in ((1.0, 70), (1.02, 76), (1.04, 82)):
        engine.observe(measurement(at, angle=angle), now=at)
    plan = engine.planner.current
    assert engine.poll(plan.press_at) is plan
    engine.cancel('LMB_RELEASED', plan.press_at+.001)

    for index in range(21):
        at = 1.12+index*.02
        engine.observe(measurement(at, angle=101), now=at)
        assert engine.poll(at) is None
    assert engine.attempt_at is None
    assert len([event for event in engine.take_events() if event['kind']=='PRESS_CLAIM']) == 1


def test_capture_gap_disarms_old_deadline_until_motion_is_measured_again():
    engine=Engine(lead_seconds=0)
    great=Arc(96,10)
    for at,angle in ((1.0,58),(1.02,64),(1.04,70),(1.06,76)):
        engine.observe(measurement(at,angle=angle,great=great),now=at)
    assert engine.planner.current is not None
    engine.observe(measurement(2.10,angle=76,great=great),now=2.10)
    assert engine.motion.estimate is None
    assert engine.planner.current is None and engine.attempt_at is None
    assert engine.poll(2.10) is None

    engine.observe(measurement(2.12,angle=82,great=great),now=2.12)
    assert engine.poll(2.12) is None
    engine.observe(measurement(2.14,angle=88,great=great),now=2.14)
    recovered=engine.planner.current
    assert recovered is not None and recovered.timing_mode=='PREDICTED'
    assert engine.generation==1
    assert engine.poll(recovered.press_at) is recovered
    assert engine.poll(recovered.press_at+.001) is None


@pytest.mark.parametrize('invalid_at,invalid_now,reason',[
    (1.07,1.16,'STALE_FRAME'),
    (1.04,1.09,'NONINCREASING_TIME'),
    (2.0,1.09,'STALE_FRAME'),
])
def test_invalid_frame_disarms_past_fallback_before_first_fresh_image(
        invalid_at,invalid_now,reason):
    engine=Engine(lead_seconds=0)
    for at,angle in ((1.0,70),(1.02,76),(1.04,82),(1.06,88)):
        engine.observe(measurement(at,angle=angle),now=at)
    former=engine.planner.current
    assert former is not None and former.press_at<1.18

    engine.observe(measurement(invalid_at,angle=92),now=invalid_now)
    assert engine.reason==reason
    assert engine.planner.current is None and engine.attempt_at is None

    engine.observe(measurement(1.18,angle=90),now=1.18)
    assert engine.poll(1.18) is None
    engine.observe(measurement(1.20,angle=96),now=1.20)
    recovered=engine.planner.current
    assert recovered is not None and recovered.timing_mode=='PREDICTED'
    assert engine.poll(recovered.press_at) is recovered


@pytest.mark.parametrize('recovery', ['moving', 'frozen', 'target_shift', 'changed_hold',
                                     'two_missing', 'prompt_lost', 'needle_ambiguous',
                                     'reversed_after_gap', 'stopped_after_gap', 'jumped_after_gap'])
def test_one_missing_white_arc_can_recover_a_revalidated_timer(recovery):
    engine=Engine(lead_seconds=0,recover_single_arc_gap=True)
    engine.bind_input_hold(1)
    for index in range(7):
        at=1+index*.010
        engine.observe(measurement(at,angle=60+5*index),now=at)
    former=engine.planner.current
    assert former is not None
    assert engine.motion.reason=='MEASURED'

    middle_at=1.070
    middle_angle=95
    restored_at=1.080
    restored_angle=90 if recovery=='frozen' else 100
    if recovery in ('reversed_after_gap','stopped_after_gap'):
        middle_at,middle_angle=1.066,95.9
        restored_at=1.072
        restored_angle=93.2 if recovery=='reversed_after_gap' else middle_angle
    elif recovery=='jumped_after_gap':
        middle_at,middle_angle=1.066,91.2
        restored_at,restored_angle=1.068,96.9
    middle=measurement(middle_at,angle=middle_angle,great=None)
    if recovery=='prompt_lost':
        middle=Measurement(1.070,None,0,None,None,(),'NO_PROMPT')
    else:
        candidates=middle.candidates
        if recovery=='needle_ambiguous':
            candidates+=measurement(1.070,angle=145).candidates
        middle=Measurement(middle_at,middle.center,.99,None,middle.good,candidates,'NO_TARGET')
    engine.observe(middle,now=middle_at)
    assert engine.planner.current is None
    assert engine.poll(middle_at+.001) is None
    if recovery=='changed_hold':
        engine.bind_input_hold(2)
    elif recovery=='two_missing':
        engine.observe(Measurement(1.075,None,0,None,None,(),'NO_PROMPT'),now=1.075)
    target=Arc(140,10) if recovery=='target_shift' else Arc(96,10)
    engine.observe(measurement(restored_at,angle=restored_angle,great=target),now=restored_at)

    if recovery=='moving':
        plan=engine.planner.current
        assert plan is not None and plan is not former
        assert plan.timing_mode=='PREDICTED'
        assert plan.press_at==pytest.approx(1.082)
        assert engine.poll(plan.press_at) is plan
    else:
        assert engine.planner.current is None
        assert engine.poll(1.082) is None


def test_expired_plan_does_not_become_an_immediate_fallback():
    engine=Engine(lead_seconds=0)
    for at,angle in ((1.0,70),(1.02,76),(1.04,82),(1.06,88)):
        engine.observe(measurement(at,angle=angle),now=at)
    former=engine.planner.current
    expired_at=former.valid_until+.003
    assert engine.poll(expired_at) is None
    assert engine.reason=='OBSERVATION_EXPIRED'
    assert engine.attempt_at is None

    engine.observe(measurement(1.12,angle=92),now=expired_at+.001)
    assert engine.poll(expired_at+.001) is None


def test_capture_source_replacement_can_confirm_after_timestamp_reset():
    engine=Engine()
    engine.observe(measurement(1.02),now=1.02)
    engine.observe(measurement(1.04),now=1.04)
    assert engine.generation==1
    engine.cancel('SOURCE_RECREATED',1.045)
    next_ring=Arc(120,10)
    engine.observe(measurement(1.01,great=next_ring),now=1.05)
    engine.observe(measurement(1.03,great=next_ring),now=1.06)
    assert engine.generation==2
    assert engine.target==next_ring


@pytest.mark.parametrize('discontinuity', ['frame-gap', 'source-recreated'])
def test_capture_age_relearns_cadence_after_discontinuity(discontinuity):
    engine=Engine()
    for n in range(4):
        at=1+n/30
        engine.observe(measurement(at,prompt=.5),now=at)
        assert engine.capture_max_age()==pytest.approx(.040 if n<3 else 2/30)
    if discontinuity=='source-recreated':
        engine.cancel('SOURCE_RECREATED',1.11)
        next_at=1.04
    else:
        next_at=1.19
    for n in range(4):
        at=next_at+n/60
        engine.observe(measurement(at,prompt=.5),now=max(1.11,at))
        assert engine.capture_max_age()==pytest.approx(.040)


def test_delayed_static_frame_discards_stale_prediction_then_reacquires_motion():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    great=Arc(106.926,10.7)

    def moving(at,angle):
        return measurement(at,angle=angle,great=great)

    for at,angle in ((1.0,353.729),(1.02,358.262),(1.036,1.888),(1.052,5.515)):
        engine.observe(moving(at,angle),now=at)
    engine.observe(moving(1.102,5.515),now=1.110)

    assert engine.planner.current is None

    for at,angle in ((1.122,10.048),(1.142,14.581)):
        engine.observe(moving(at,angle),now=at)
    plan=engine.planner.current
    assert plan is not None
    assert plan.timing_mode=='PREDICTED'
    assert plan.target_grade=='GREAT'
    assert plan.press_at>1.142


def test_slow_observed_needle_does_not_trigger_start_age_blind_press():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    great=Arc(96,10)

    for at,angle in ((1.0,70),(1.02,70.48),(1.06,71.44),(1.10,72.4),
                     (1.14,73.36),(1.18,74.32)):
        engine.observe(measurement(at,angle=angle,great=great),now=at)

    assert engine.active
    assert engine.planner.current is None
    engine.observe(measurement(1.22,angle=75.28,great=great),now=1.22)
    engine.observe(measurement(1.26,angle=76.24,great=great),now=1.26)

    assert engine.planner.current is not None
    assert engine.planner.current.timing_mode=='PREDICTED'


def test_prompt_loss_disarms_fallback_even_with_a_residual_white_arc():
    engine = Engine()
    engine.observe(measurement(1.0), now=1.0)
    engine.observe(measurement(1.02, angle=75), now=1.02)
    assert engine.active
    assert sum(event['kind'] == 'BEGIN' for event in engine.take_events()) == 1

    engine.observe(measurement(1.05, prompt=.66, angle=82, great=Arc(120, 10)), now=1.05)
    assert engine.active
    assert engine.target == Arc(96, 10)
    assert engine.poll(1.05) is None
    assert engine.attempt_at is None

    engine.observe(measurement(1.15, prompt=.66, angle=105), now=1.15)
    assert not engine.active
    ended=[event for event in engine.take_events() if event['kind']=='END']
    assert len(ended)==1 and ended[0]['reason']=='RING_ENDED' and not ended[0]['pressed']


def test_visible_geometry_change_never_revives_an_old_white_target():
    engine=Engine(lead_seconds=0,seed_confirmed_motion=True)
    for at,angle in ((1.0,70),(1.02,76),(1.04,82)):
        engine.observe(measurement(at,angle=angle),now=at)
    old=engine.planner.current
    assert old is not None

    new_target=Arc(130,10)
    engine.observe(measurement(1.06,angle=88,great=new_target),now=1.06)
    assert engine.poll(1.06) is None
    assert engine.attempt_at is None
    engine.observe(measurement(1.08,angle=94,great=new_target),now=1.08)
    assert engine.generation==2
    assert engine.planner.current.target_phase==new_target.center
    assert engine.poll(old.press_at) is None
    for at,angle in ((1.12,106),(1.14,112),(1.16,118)):
        engine.observe(measurement(at,angle=angle,great=new_target),now=at)
    plan=engine.planner.current
    assert engine.poll(plan.press_at) is plan


def test_missing_prompt_and_arc_clear_the_pending_attempt_until_motion_returns():
    engine=Engine(lead_seconds=0)
    for at,angle in ((1.0,70),(1.02,76),(1.04,82)):
        engine.observe(measurement(at,angle=angle),now=at)
    old=engine.planner.current
    assert old is not None

    lost=Measurement(1.08,(160,162.5),.16,None,None,(),'NO_TARGET')
    engine.observe(lost,now=1.09)
    assert engine.planner.current is None
    assert engine.poll(old.press_at) is None
    assert not engine.planner.fired

    engine.observe(measurement(1.12,angle=89),now=1.12)
    engine.observe(measurement(1.14,angle=95),now=1.14)
    recovered=engine.planner.current
    assert recovered is not None and recovered.timing_mode=='PREDICTED'
    assert recovered.target_phase==101
    assert engine.poll(recovered.press_at) is recovered
    assert engine.poll(recovered.press_at+.001) is None


def test_target_change_after_ring_loss_does_not_revive_the_old_attempt():
    engine=Engine(lead_seconds=0)
    for at,angle in ((1.0,70),(1.02,76),(1.04,82)):
        engine.observe(measurement(at,angle=angle),now=at)
    engine.observe(Measurement(1.08,(160,162.5),.16,None,None,(),'NO_TARGET'),now=1.09)

    new_target=Arc(250,10)
    engine.observe(measurement(1.10,angle=89,great=new_target),now=1.10)
    assert engine.poll(1.11) is None
    engine.observe(measurement(1.12,angle=95,great=new_target),now=1.12)

    assert engine.generation==2 and engine.target==new_target
    ended=[event for event in engine.take_events() if event['kind']=='END']
    assert len(ended)==1 and not ended[0]['pressed']


def test_frenzy_target_change_keeps_measured_motion():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)
    for i,angle in enumerate((30,36,42,48,54,60)):
        engine.observe(measurement(1+i*.02,angle=angle,great=Arc(96,10)),now=1+i*.02)
    assert engine.motion.estimate is not None
    assert engine.active
    engine.planner.fired=True
    engine.observe(measurement(1.12,angle=66,great=Arc(150,10)),now=1.12)
    assert engine.generation==2
    assert engine.planner.current is not None
    engine.observe(measurement(1.14,angle=72,great=Arc(150,10)),now=1.14)
    assert engine.generation==2
    assert engine.motion.estimate is not None
    assert engine.planner.current is not None


def test_frenzy_speed_jump_cannot_plan_with_the_previous_check_speed():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    for i,angle in enumerate((30,36,42,48,54,60)):
        engine.observe(measurement(1+i*.02,angle=angle,great=Arc(96,10)),
                       now=1+i*.02)
    assert engine.motion.estimate is not None
    assert abs(engine.motion.estimate.speed-300)<1
    engine.planner.fired=True

    engine.observe(measurement(1.12,angle=86,great=Arc(220,10)),now=1.12)
    assert engine.planner.current is None

    engine.observe(measurement(1.14,angle=112,great=Arc(220,10)),now=1.14)
    plan=engine.planner.current
    assert plan is not None
    assert plan.timing_mode=='PREDICTED'
    assert abs(engine.motion.estimate.speed-1300)<1
    assert plan.press_at<1.25


def test_small_frenzy_arc_change_still_requires_confirmation():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    for i,angle in enumerate((30,36,42,48,54,60)):
        engine.observe(measurement(1+i*.02,angle=angle,great=Arc(96,10)),now=1+i*.02)
    engine.planner.fired=True

    engine.observe(measurement(1.12,angle=66,great=Arc(101,10)),now=1.12)
    assert engine.generation==1
    assert engine.planner.current is None

    engine.observe(measurement(1.14,angle=72,great=Arc(101,10)),now=1.14)
    assert engine.generation==2
    assert engine.planner.current is not None


def test_frenzy_after_full_turn_aims_at_current_revolution():
    engine=Engine(lead_seconds=.06,lead_uncertainty=.015)
    for i,angle in enumerate((340,350,0,10,20,30)):
        engine.observe(measurement(1+i*.02,angle=angle,great=Arc(96,10)),now=1+i*.02)
    assert engine.motion.estimate.phase>360
    engine.planner.fired=True
    engine.observe(measurement(1.12,angle=40,great=Arc(90,10)),now=1.12)
    engine.observe(measurement(1.14,angle=50,great=Arc(90,10)),now=1.14)
    assert engine.generation==2
    assert engine.planner.target_phase>360
    assert engine.planner.current.press_at>1.14


def test_frenzy_reacquire_keeps_revolution_after_fit_reset():
    engine=Engine(lead_seconds=.035,lead_uncertainty=.020)
    for i,angle in enumerate((340,350,0,10,20,30)):
        engine.observe(measurement(1+i*.02,angle=angle,great=Arc(96,10)),now=1+i*.02)
    assert engine.motion.estimate.phase>360
    engine.planner.fired=True

    engine.motion.reset_fit()
    assert engine.motion.last_unwrapped is None
    assert engine.motion.unwrap_floor>360

    engine.observe(measurement(1.12,angle=40,great=Arc(220,10)),now=1.12)
    engine.observe(measurement(1.14,angle=75,great=Arc(220,10)),now=1.14)

    plan=engine.planner.current
    assert plan is not None
    assert plan.target_phase==585
    assert plan.press_at>1.14


def test_short_backward_sample_after_tracking_loss_cannot_add_a_turn():
    engine = Engine(lead_seconds=0)
    target = Arc(85, 10)
    for index, angle in enumerate((38, 44, 50, 56, 48, 53, 62)):
        now = 1 + index*.02
        engine.observe(measurement(now, angle=angle, great=target), now=now)
        assert engine.poll(now) is None

    engine.observe(measurement(1.14, angle=68, great=target), now=1.14)

    assert engine.motion.estimate.phase == pytest.approx(68)
    assert engine.planner.current.press_at == pytest.approx(1.14+22/300)
    assert engine.planner.current.timing_mode == 'PREDICTED'
