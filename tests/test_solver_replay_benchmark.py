from dataclasses import asdict
import json

import pytest

from tools.benchmark_solver_replay import benchmark
from vd.vision import Arc, Measurement, Needle


def _write_jsonl(path, rows):
    path.write_text(''.join(json.dumps(row)+'\n' for row in rows))


def _row(index, *, observed=None, applied=True):
    at = 1.0+index*.010
    actual = Measurement(at, (160,120), 1., Arc(35,10), None,
        (Needle(index*5, 80, 1, 40, 2),), 'OK')
    corrupted = asdict(actual)
    corrupted['candidates'] = [asdict(Needle(200, 80, 1, 40, 2))]
    return dict(sequence=index, media_time=at, decision_time=at+.004, held=True,
        source_epoch=[1,2], source_generation=3,
        state=dict(generation=1, measurement=corrupted, raw_measurement=asdict(actual),
            measurement_timing=dict(observed_at=at+.004 if observed is None else observed,
                                    applied=applied)))


@pytest.mark.parametrize('cutoff,expected', [
    (1.076, {'censored_at_historical_input': 1}),
    (1.085, {'PREDICTED': 1}),
])
def test_cached_benchmark_uses_raw_future_preclaim_frames(tmp_path, cutoff, expected):
    _write_jsonl(tmp_path/'events.jsonl', [
        dict(kind='BEGIN', generation=1, at=1.01),
        dict(kind='PRESS_CLAIM', generation=1, at=cutoff),
        dict(kind='KEYDOWN', generation=1, at=1.100, great=dict(start=35, width=10)),
        dict(kind='BEGIN', generation=2, at=1.101),
    ])
    rows = [_row(i) for i in range(8)] + [
        _row(8, observed=1.090), _row(9, applied=False), _row(10),
    ]
    _write_jsonl(tmp_path/'frames.jsonl', rows)
    (tmp_path/'manifest.json').write_text('{"lead_seconds":0,"capture_source":"vulkan"}')

    result = benchmark(tmp_path)

    assert result['checks'] == 2
    assert result['checks_without_keydown'] == 1
    assert result['preinput_observations'] == 8
    assert result['omitted']['at_or_after_historical_input'] == 2
    assert result['omitted']['not_applied_or_disarmed'] == 1
    assert result['visual_forecast']['samples'] > 0
    assert result['visual_forecast']['p95_absolute_degrees'] < 1e-8
    assert result['forecast_by_motion_reason'] == {'EARLY_MOTION': result['visual_forecast']}
    assert result['fast_forecast_by_motion_reason'] == {}
    assert result['virtual_first_claims'] == expected
    assert result['game_outcome_measured'] is False


def test_cached_benchmark_requires_closed_or_snapshot_recording(tmp_path):
    (tmp_path/'manifest.json').write_text('{"recording_state":"started"}')
    with pytest.raises(ValueError, match='open recording'):
        benchmark(tmp_path)


@pytest.mark.parametrize('stop,expected', [
    ('RING_ENDED', {'PREDICTED': 1}), ('released_and_reheld', {'no_virtual_claim': 1}),
    ('LMB_RELEASED', {}), ('earlier_claim', {}), ('short_trace', {'insufficient_observations': 1}),
])
def test_cached_benchmark_reports_rings_without_recorded_input_separately(tmp_path, stop, expected):
    events = [dict(kind='BEGIN', generation=1, at=1.01, target=dict(start=35,width=10)),
              dict(kind='END', generation=1, at=1.15, pressed=False,
                   reason='LMB_RELEASED' if stop=='LMB_RELEASED' else 'RING_ENDED')]
    if stop=='earlier_claim':
        events.insert(1,dict(kind='PRESS_CLAIM',generation=1,at=1.08))
    rows = [_row(i) for i in range(1 if stop=='short_trace' else 12)]
    if stop=='released_and_reheld':
        for index,row in enumerate(rows):
            row['state']['input_hold_epoch']=1 if index<6 else 2
    _write_jsonl(tmp_path/'events.jsonl',events)
    _write_jsonl(tmp_path/'frames.jsonl',rows)
    (tmp_path/'manifest.json').write_text('{"lead_seconds":0,"capture_source":"vulkan"}')

    result = benchmark(tmp_path)
    assert result['missed_ring_virtual_claims'] == expected
    candidates = result['missed_ring_candidates']
    assert len(candidates) == expected.get('PREDICTED', 0)
    if candidates:
        assert candidates[0]['generation'] == 1
        assert candidates[0]['press_at'] < candidates[0]['last_observation_at']
    assert not result['virtual_first_claims']
    assert result['visual_forecast']['samples'] == 0
