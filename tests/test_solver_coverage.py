import json

from tools.audit_solver_coverage import audit


def test_coverage_report_distinguishes_predicted_and_blind_attempts(tmp_path):
    events = [
        {'kind': 'BEGIN', 'generation': 1},
        {'kind': 'KEYDOWN', 'generation': 1,
         'plan': {'target_grade': 'GREAT', 'timing_mode': 'BLIND_NO_MOTION'}},
        {'kind': 'BEGIN', 'generation': 2},
        {'kind': 'KEYDOWN', 'generation': 2,
         'plan': {'target_grade': 'GREAT'}},
    ]
    (tmp_path / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n')

    result = audit(tmp_path)

    assert result['checks_with_keydown'] == 2
    assert result['timing_modes'] == {'BLIND_NO_MOTION': 1, 'PREDICTED': 1}


def test_rescore_uses_measurement_availability_and_ignores_frames_after_end(tmp_path):
    arc = dict(start=100, width=10)
    motion = dict(at=.99, phase=101, speed=300, residual=.1, speed_scatter=2,
                  last_motion_at=.99, samples=8)
    events = [
        dict(kind='BEGIN', generation=1, at=.9),
        dict(kind='KEYDOWN', generation=1, at=1, frame_at=.99, great=arc,
             prefire_motion=motion),
        dict(kind='END', generation=1, at=1.08, reason='LMB_RELEASED'),
    ]
    (tmp_path/'events.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n')
    frames = []
    for timestamp, observed, decision, angle, applied in (
        (1.02, 1.03, 1.03, 105, True), (1.04, 1.05, 1.09, 105, True),
        (1.06, 1.07, 1.10, 120, False), (1.16, 1.17, 1.18, 120, True)
    ):
        needle = dict(angle=angle, strength=1, radial_support=1, contrast=1, angular_width=2)
        measurement = dict(timestamp=timestamp, center=(160, 120), prompt_score=1,
                           great=arc, good=None, candidates=[needle], reason='OK')
        frames.append(dict(decision_time=decision, held=True, state=dict(generation=1,
            measurement=measurement, measurement_timing=dict(observed_at=observed, applied=applied))))
    (tmp_path/'frames.jsonl').write_text('\n'.join(map(json.dumps, frames)) + '\n')

    result = audit(tmp_path, rescore=True)['rescored_cv']

    assert result['labels'] == {'CV_GREAT': 1}
    assert result['changed'][0]['reason'] == 'END_LMB_RELEASED'
