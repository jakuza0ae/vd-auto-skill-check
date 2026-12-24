import json

import numpy as np
import pytest

from vd import runtime


@pytest.mark.parametrize('additive',[False,True])
def test_replay_reads_legacy_and_separate_timing_components(tmp_path,monkeypatch,additive):
    manifest=dict(lead_seconds=.035,lead_uncertainty=.020,learn_lead=True)
    settings=dict(lead_seconds=.040,lead_uncertainty=.023)
    if additive:
        manifest['timing_model']='response_plus_dispatch_v1'
        settings['timing_components']=dict(response_delay=.035,response_uncertainty=.020,
            dispatch_delay=.005,dispatch_uncertainty=.003)
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    row=dict(sequence=1,decision_time=1.,media_time=1.,held=True,state=settings)
    monkeypatch.setattr(runtime,'read_recording',lambda _:iter([(row,np.zeros((240,320,3),np.uint8))]))
    result=runtime.replay(tmp_path)
    assert result['frames']==1
    assert result['claims']==0
    assert not result['game_outcome_measured']


def test_replay_rejects_mismatched_component_sum(tmp_path,monkeypatch):
    manifest=dict(lead_seconds=.035,lead_uncertainty=.020,learn_lead=True,
        timing_model='response_plus_dispatch_v1')
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    settings=dict(lead_seconds=.060,lead_uncertainty=.023,
        timing_components=dict(response_delay=.035,response_uncertainty=.020,
            dispatch_delay=.005,dispatch_uncertainty=.003))
    row=dict(sequence=1,decision_time=1.,media_time=1.,held=True,state=settings)
    monkeypatch.setattr(runtime,'read_recording',lambda _:iter([(row,np.zeros((240,320,3),np.uint8))]))
    with pytest.raises(ValueError,match='timing components'):
        runtime.replay(tmp_path)


@pytest.mark.parametrize('discarded', [None, 'LMB_HOLD_CHANGED'])
def test_replay_does_not_apply_a_discarded_measurement(tmp_path, monkeypatch, discarded):
    from vd.vision import Arc, Measurement, Needle

    manifest = dict(lead_seconds=0, lead_uncertainty=0, seed_confirmed_motion=True)
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    measured = []

    class Detector:
        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, **_):
            measured.append(timestamp)
            angle = 30 + 300 * (timestamp-1)
            return Measurement(timestamp, (160, 120), .99, Arc(40, 10), None,
                               (Needle(angle, 80, 1, 40, 2),), 'OK')

    invalid = {'applied': False}
    if discarded:
        invalid['discarded_reason'] = discarded
    rows = [
        (dict(sequence=1, media_time=1.0, decision_time=1.0, held=True,
              state={'input_hold_epoch': 1}), None),
        (dict(sequence=2, media_time=1.02, decision_time=1.02, held=True,
              state={'input_hold_epoch': 1}), None),
        (dict(sequence=3, media_time=1.04, decision_time=1.07, held=True,
              state={'measurement_timing': invalid}), None),
        (dict(sequence=4, media_time=1.08, decision_time=1.08, held=True,
              state={'input_hold_epoch': 2}), None),
    ]
    monkeypatch.setattr(runtime, 'Detector', Detector)
    monkeypatch.setattr(runtime, 'read_recording', lambda _: iter(rows))

    result = runtime.replay(tmp_path)

    assert measured == ([1.0, 1.02, 1.08] if discarded else [1.0, 1.02])
    assert result['frames'] == (4 if discarded else 2)
    assert result['claims'] == 0
    assert result['events'][-1]['reason'] == 'REPLAY_ENDED'


def test_replay_recreates_engine_when_source_epoch_changes_without_generation_change(tmp_path,monkeypatch):
    from vd.vision import Arc,Measurement,Needle
    (tmp_path/'manifest.json').write_text(json.dumps(dict(lead_seconds=0,lead_uncertainty=0)))
    class Detector:
        roi_offset=(0,0)
        def __init__(self,**_):
            pass
        def measure(self,image,timestamp,**_):
            phase=30+300*(timestamp-1)
            return Measurement(timestamp,(160,162.5),.99,Arc(130,10),Arc(141,42),
                (Needle(phase,80,.9,30,2),),'OK')
    rows=[]
    for index in range(4):
        row=dict(sequence=index,decision_time=1+index*.02,media_time=1+index*.02,
            held=True,source_generation=1,source_epoch=[3,100 if index<3 else 200])
        rows.append((row,np.zeros((240,320,3),np.uint8)))
    monkeypatch.setattr(runtime,'Detector',Detector)
    monkeypatch.setattr(runtime,'read_recording',lambda _:iter(rows))
    result=runtime.replay(tmp_path)
    assert any(event['kind']=='END' and event['reason']=='SOURCE_RECREATED' for event in result['events'])
    assert result['claims']==0


@pytest.mark.parametrize('case,claims', [('fresh', 1), ('source_changed', 0),
    ('lmb_released', 0), ('lmb_reheld', 0), ('capture_stalled', 0), ('early_observation', 0)])
def test_replay_checks_capture_and_sampled_lmb_before_a_pending_timer(tmp_path,monkeypatch,case,claims):
    from vd.vision import Arc, Measurement, Needle

    (tmp_path/'manifest.json').write_text(json.dumps(dict(lead_seconds=0,lead_uncertainty=0,
                                                         capture_source='vulkan')))
    target=Arc(96,10)

    class Detector:
        def __init__(self, **_):
            pass

        def measure(self, _image, timestamp, **_):
            if timestamp>1.064:
                return Measurement(timestamp,None,0,None,None,(),'NO_PROMPT')
            phase=67+300*(timestamp-1)
            return Measurement(timestamp,(160,120),.99,target,None,
                               (Needle(phase,80,.9,30,2),),'OK')

    rows=[]
    for index in range(4 if case=='capture_stalled' else 5):
        at=1+index*.016
        rows.append((dict(sequence=index,media_time=at,received_time=at+.005,
                          decision_time=at+.006,held=True,source_epoch=[3,1],
                          source_generation=1,state={'input_hold_epoch':1}), None))
    received=1.105 if case in ('source_changed','lmb_released','lmb_reheld') else 1.15
    if case in ('fresh', 'early_observation'):
        state={'input_hold_epoch':1}
        if case=='early_observation':
            state['measurement_timing']={'observed_at':1.109}
        rows.append((dict(sequence=5,media_time=1.09,received_time=1.095,
                          decision_time=1.14,held=True,source_epoch=[3,1],
                          source_generation=1,state=state), None))
    rows.append((dict(sequence=6,media_time=received-.005,received_time=received,
                      decision_time=received+.025,held=case!='lmb_released',
                      source_epoch=[3,2 if case=='source_changed' else 1],
                      source_generation=1,state={'input_hold_epoch':2 if case=='lmb_reheld' else 1}), None))
    monkeypatch.setattr(runtime,'Detector',Detector)
    monkeypatch.setattr(runtime,'read_recording',lambda _: iter(rows))

    result=runtime.replay(tmp_path)

    assert result['claims']==claims
    assert not result['game_outcome_measured']


@pytest.mark.parametrize(('last_frame', 'next_receipt', 'expected'), [
    (1.30, 1.33, 'PRESS_CLAIM'),
    (1.30, 1.319, None),
    (1.26, 1.33, 'CAPTURE_STALLED'),
])
def test_replay_services_fallback_only_while_waiting_for_capture(
        tmp_path, monkeypatch, last_frame, next_receipt, expected):
    from vd.vision import Arc, Measurement

    manifest = dict(lead_seconds=0, lead_uncertainty=0, capture_source='vulkan')
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))

    class Detector:
        def __init__(self, **_):
            pass

        def measure(self, _image, at, **_):
            if at > last_frame:
                return Measurement(at, None, 0, None, None, (), 'NO_PROMPT')
            return Measurement(at, (160, 120), .99, Arc(96, 10), None, (), 'NO_NEEDLE')

    rows = []
    for index in range(round((last_frame-1)/.02)+1):
        at = round(1 + index*.02, 2)
        rows.append((dict(sequence=index, media_time=at, received_time=at,
                          decision_time=at, held=True), None))
    rows.append((dict(sequence=len(rows), media_time=next_receipt-.002,
                      received_time=next_receipt, decision_time=next_receipt+.008,
                      held=True), None))
    monkeypatch.setattr(runtime, 'Detector', Detector)
    monkeypatch.setattr(runtime, 'read_recording', lambda _: iter(rows))

    result = runtime.replay(tmp_path)

    timer_events = [event for event in result['events']
                    if event['kind'] in ('PRESS_CLAIM', 'CAPTURE_STALLED')]
    assert [event['kind'] for event in timer_events] == ([expected] if expected else [])
    if expected:
        assert timer_events[0]['at'] == pytest.approx(1.32)
    if expected == 'PRESS_CLAIM':
        assert timer_events[0]['plan']['fallback_reason'] == 'TRACKING_UNAVAILABLE'
