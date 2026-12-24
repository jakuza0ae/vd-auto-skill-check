from vd.engine import Engine
from vd.vision import Arc, Measurement, Needle


def measurement(at, angle):
    return Measurement(at, (160.0, 162.5), .99, Arc(96, 10), Arc(107, 42),
                       (Needle(angle, 75, .8, 30, 2),), 'OK')


def test_unpressed_ring_end_reports_state_before_invalidation():
    engine = Engine(lead_seconds=.035, lead_uncertainty=.020)
    engine.observe(measurement(1.0, 70), now=1.0)
    engine.observe(measurement(1.02, 75), now=1.02)
    engine.take_events()

    assert engine.active
    assert not engine.planner.fired

    engine.cancel('RING_ENDED', 1.25)
    events = engine.take_events()

    diagnostic = next(event for event in events
                      if event['kind'] == 'MISSED_END_DIAGNOSTIC')
    assert diagnostic['end_reason'] == 'RING_ENDED'
    assert diagnostic['planner_reason_before_end'] != 'RING_ENDED'
    assert diagnostic['motion_reason_before_end'] == engine.motion.reason or diagnostic['motion_reason_before_end']
    assert 'plan_before_end' in diagnostic
    assert 'motion_before_end' in diagnostic
    assert diagnostic['started_at'] is not None

    end = next(event for event in events if event['kind'] == 'END')
    assert end['reason'] == 'RING_ENDED'
    assert end['pressed'] is False


def test_unpressed_ring_end_keeps_the_first_frame_of_its_final_loss():
    engine = Engine(lead_seconds=0)
    for i, angle in enumerate((62,68,74,80)):
        at=1+i*.020
        engine.observe(measurement(at,angle),now=at+.005)
    original=engine.planner.current
    assert original is not None

    def lost(at):
        engine.observe(Measurement(at,None,0,None,None,(),'NO_PROMPT'),now=at+.005)

    lost(1.080)
    engine.observe(measurement(1.100,92),now=1.105)
    lost(1.120)
    for at in (1.150,1.190,1.225):
        lost(at)
    event=next(item for item in engine.take_events() if item['kind']=='MISSED_END_DIAGNOSTIC')
    loss=event['visibility_loss']
    assert loss['frame_at']==1.120
    assert loss['observed_at']==1.125
    assert loss['measurement_reason']=='NO_PROMPT'
    assert loss['tracking']['plan'] is None
    assert loss['tracking']['reason']!='RING_NOT_VISIBLE'


def test_unpressed_ring_end_keeps_a_live_plan_before_prompt_disappears():
    engine=Engine(lead_seconds=0)
    for i,angle in enumerate((62,68,74,80)):
        at=1+i*.020
        engine.observe(measurement(at,angle),now=at+.005)
    before=engine.planner.current
    assert before is not None
    for at in (1.080,1.120,1.160,1.190):
        engine.observe(Measurement(at,None,0,None,None,(),'NO_PROMPT'),now=at+.005)

    event=next(item for item in engine.take_events() if item['kind']=='MISSED_END_DIAGNOSTIC')
    assert event['plan_before_end'] is None
    loss=event['visibility_loss']
    assert loss['frame_at']==1.080
    assert loss['tracking']['plan']['press_at']==before.press_at
    assert loss['tracking']['motion']['speed']>0
