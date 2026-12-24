import json

import pytest

from tools.compare_solver_sessions import check_detail,main,present_intervals,summarize,write_outcome_template


def native(generation,counts,total_ns):
    histogram=[0]*256
    for bucket,count in counts.items():
        histogram[bucket]=count
    return dict(kind='NATIVE_PRESENT_TIMING',status=dict(pid=7,init_timestamp_ns=1,
        present_timing=dict(generation=generation,histogram=histogram,
            bucket_width_ns=1_000_000,samples=sum(histogram),sum_ns=total_ns)))


def test_present_comparison_excludes_pre_recording_and_swapchain_history():
    result=present_intervals([
        native(1,{10:100},1_000_000_000),
        native(1,{10:102,40:1},1_060_000_000),
        native(2,{255:7},3_000_000_000),
        native(2,{255:8},3_300_000_000)])
    assert result['samples']==4
    assert result['mean_ms']==90
    assert result['p50_lower_ms']==10
    assert result['p99_lower_ms']==255
    assert result['p99_upper_ms'] is None
    assert not result['display_or_gpu_frame_time_measured']


def test_counter_reversal_is_not_reported_as_improvement():
    with pytest.raises(ValueError,match='Non-monotonic'):
        present_intervals([native(1,{10:10},100_000_000),native(1,{10:9},90_000_000)])


def test_native_roi_totals_use_only_intervals_with_an_attached_consumer(tmp_path):
    def snapshot(epoch, presents, rois, attached):
        row = native(1, {}, 0)
        row['status'].update(init_timestamp_ns=epoch, frames_presented=presents,
                             captures=rois, consumer_active=attached, native_source_sha256='test-build')
        return row

    (tmp_path/'manifest.json').write_text(json.dumps(dict(capture_source='vulkan')))
    rows = [dict(kind='BEGIN', generation=1), dict(kind='KEYDOWN', generation=1),
            snapshot(1, 10, 0, False), snapshot(1, 100, 30, True),
            snapshot(1, 120, 45, True), snapshot(1, 135, 48, False),
            snapshot(1, 150, 50, True), snapshot(2, 3, 1, True), snapshot(2, 8, 5, True)]
    (tmp_path/'events.jsonl').write_text('\n'.join(map(json.dumps, rows)) + '\n')
    result = summarize(tmp_path)
    assert result['keydowns'] == 1
    assert result['vulkan_native_roi_delivery'] == dict(sample_intervals=2, present_calls=25,
                                                       published_rois=19, native_builds=['test-build'])


def test_cv_prediction_never_becomes_confirmed_game_verdict(tmp_path):
    events=[dict(kind='BEGIN',generation=1),dict(kind='BEGIN',generation=2),
        dict(kind='KEYDOWN',generation=1,plan=dict(target_grade='GREAT')),
        dict(kind='CV_LANDING',generation=1,landing=dict(label='GREAT'))]
    (tmp_path/'events.jsonl').write_text('\n'.join(json.dumps(e) for e in events))
    result=summarize(tmp_path)
    assert result['cv_predictions']=={'GREAT':1}
    assert result['game_outcomes']==dict(confirmed={},unknown=2,great_rate=None)
    csv_path=tmp_path/'verdicts.csv'
    write_outcome_template(tmp_path,csv_path)
    csv_path.write_text('generation,outcome,evidence\n1,GOOD,video 00:13 HUD verdict\n2,UNKNOWN,\n')
    result=summarize(tmp_path,csv_path)
    assert result['game_outcomes']==dict(confirmed={'GOOD':1},unknown=1,great_rate=0)
    csv_path.write_text('generation,outcome,evidence\n1,GREAT,\n')
    with pytest.raises(ValueError,match='evidence'):
        summarize(tmp_path,csv_path)


def test_windows_one_session_uses_actual_dxgi_clock_order(tmp_path, monkeypatch, capsys):
    (tmp_path/'manifest.json').write_text(json.dumps(dict(capture_source='dxgi',
        performance=dict(active_source_age_ms=dict(samples=1,p95=50),dxgi_stale_before_cv=2))))
    row=dict(media_time=1.000,source_acquired_time=1.004,copy_completed_time=1.009,
             received_time=1.014,published_time=1.016,decision_time=1.050)
    (tmp_path/'frames.jsonl').write_text(json.dumps(row)+'\n')
    events=[dict(kind='BEGIN',generation=1),dict(kind='INPUT_DEADLINE_MISSED',generation=1),
            dict(kind='KEYDOWN',generation=2,at=1.078,claimed_at=1.074,requested_at=1.077,
                 plan=dict(timing_mode='PREDICTED',intended_press_at=1.072),
                 timing_components=dict(dispatch_delay=.007)),
            dict(kind='KEYDOWN',generation=3,at=1.100,requested_at=1.094,
                 plan=dict(timing_mode='LAST_CHANCE',fallback_reason='CENTER_PASSED'))]
    (tmp_path/'events.jsonl').write_text('\n'.join(json.dumps(e) for e in events))
    monkeypatch.setattr('sys.argv',['compare_solver_sessions.py',str(tmp_path)])

    main()

    result=json.loads(capsys.readouterr().out)
    assert result['capture_timing']['receive_to_publish']['p95_ms']==pytest.approx(2)
    assert result['capture_timing']['present_to_acquire']['p95_ms']==pytest.approx(4)
    assert result['capture_timing']['publish_to_decision']['p95_ms']==pytest.approx(34)
    assert result['windows_dispatch']['pre_keydown']['samples']==1
    assert result['windows_dispatch']['sendinput']['samples']==2
    assert result['windows_dispatch']['predicted_center_offset']['p95_ms']==pytest.approx(-1)
    assert result['windows_dispatch']['pre_keydown_deadline_misses']==1
    assert result['windows_dispatch']['last_chance_reasons']=={'CENTER_PASSED':1}
    assert result['windows_runtime_timing']['dxgi_stale_before_cv']==2
    assert result['game_outcomes']==dict(confirmed={},unknown=3,great_rate=None)


def test_vulkan_dispatch_timing_is_reported_without_a_manifest(tmp_path):
    frame=dict(timestamp_kind='vulkan_monotonic',media_time=1.0,copy_completed_time=1.006,
               published_time=1.009,received_time=1.010,decision_time=1.014)
    (tmp_path/'frames.jsonl').write_text(json.dumps(frame)+'\n')
    key=dict(kind='KEYDOWN',generation=1,at=1.024,claimed_at=1.023,requested_at=1.0235,
             plan=dict(timing_mode='PREDICTED',intended_press_at=1.022),
             timing_components=dict(dispatch_delay=.003))
    (tmp_path/'events.jsonl').write_text(json.dumps(key)+'\n')

    result=summarize(tmp_path)

    assert result['capture_source']=='vulkan'
    assert not result['manifest_present']
    assert result['capture_timing']['publication']['p95_ms']==pytest.approx(3)
    assert result['vulkan_dispatch']['uinput']['p95_ms']==pytest.approx(.5)
    assert result['vulkan_dispatch']['predicted_center_offset']['p95_ms']==pytest.approx(-1)
    assert result['vulkan_dispatch']['absolute_predicted_center_offset']['p95_ms']==pytest.approx(1)
    assert result['game_outcomes']==dict(confirmed={},unknown=1,great_rate=None)


@pytest.mark.parametrize('explicit_capture', [False, True])
def test_check_detail_separates_source_and_decision_time_across_keydown(tmp_path, explicit_capture):
    events = [
        dict(kind='BEGIN', generation=7, at=1.8),
        dict(kind='KEYDOWN', generation=7, at=2.0, claimed_at=1.999,
             requested_at=1.9995, frame_at=1.99, prefire_motion=dict(at=1.98),
             great=dict(start=354, width=10), plan=dict(timing_mode='PREDICTED',
             press_at=1.998, latest_press_at=2.005)),
        dict(kind='END', generation=7, at=2.2, reason='GEOMETRY_CHANGED'),
        dict(kind='CV_LANDING', generation=7, at=2.2,
             landing=dict(label='CV_GREAT', angle=1, reason='END_GEOMETRY_CHANGED')),
    ]
    if explicit_capture:
        events[1].update(capture_frame_at=1.995, capture_frame_sequence=3)
    (tmp_path/'events.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n')
    rows = []
    for sequence, generation, media, decision, angle in (
        (1, 7, 1.8, 1.81, 330), (2, 7, 1.99, 2.003, 358),
        (3, 7, 2.01, 2.03, 1), (4, 8, 2.02, 2.04, 45)
    ):
        rows.append(dict(sequence=sequence, media_time=media, decision_time=decision,
                         state=dict(generation=generation, measurement=dict(
                             reason='OK', candidates=[dict(angle=angle)]))))
    rows[1].update(received_time=1.991, consumed_time=1.997)
    rows[1]['state'].update(measurement_timing=dict(submitted_at=1.998, finished_at=1.9995,
                                                   observed_at=2.002),
                            plan=dict(timing_mode='PREDICTED', press_at=1.999))
    (tmp_path/'frames.jsonl').write_text('\n'.join(map(json.dumps, rows)) + '\n')

    result = summarize(tmp_path, detail_generations=[7, 99])

    detail = result['check_details']['7']
    assert result['check_details']['99'] is None
    assert result['game_outcomes'] == dict(confirmed={}, unknown=1, great_rate=None)
    assert result['end_reasons'] == {'GEOMETRY_CHANGED': 1}
    assert detail['scheduled_keydown_offset_ms'] == pytest.approx(2)
    assert detail['latest_keydown_offset_ms'] == pytest.approx(-5)
    assert detail['wake_lag_ms'] == pytest.approx(1)
    assert detail['capture_age_at_keydown_ms'] == pytest.approx(5 if explicit_capture else 10)
    assert detail['capture_frame_sequence'] == (3 if explicit_capture else None)
    assert detail['capture_timestamp_source'] == (
        'dispatch_checked_frame' if explicit_capture else 'legacy_frame_at')
    assert detail['motion_age_at_keydown_ms'] == pytest.approx(20)
    assert detail['cv_landings'][0]['center_offset_degrees'] == 2
    assert [(frame['sequence'], frame['generation']) for frame in detail['measurements']] == [
        (2, 7), (3, 7), (4, 8)]
    prior = detail['measurements'][0]
    assert prior['source_offset_ms'] == pytest.approx(-10)
    assert prior['capture_received_offset_ms'] == pytest.approx(-9)
    assert prior['capture_handoff_ms'] == pytest.approx(6)
    assert prior['cv_submission_delay_ms'] == pytest.approx(1)
    assert prior['cv_finished_offset_ms'] == pytest.approx(-.5)
    assert prior['cv_available_offset_ms'] == pytest.approx(2)
    assert prior['cv_ready_to_observation_ms'] == pytest.approx(2.5)
    assert prior['decision_offset_ms'] == pytest.approx(3)
    assert prior['predicted_press_offset_ms'] == pytest.approx(-1)
    assert prior['needle_center_offsets_degrees'] == [-1]
    assert detail['measurements'][1]['capture_handoff_ms'] is None
    assert detail['measurements'][1]['cv_ready_to_observation_ms'] is None


@pytest.mark.parametrize('case', ['confirmed', 'during_send', 'skipped', 'source_changed',
                                  'hold_changed', 'discarded', 'ambiguous', 'target_shift'])
def test_check_detail_interpolates_only_contiguous_preinput_crossings(case):
    key = dict(kind='KEYDOWN', generation=7, at=1., requested_at=.998,
               great=dict(start=355, width=10), plan=dict(target_phase=360),
               prefire_motion=dict(at=.970, phase=350, speed=500))
    rows = []
    for sequence, media, angle in ((3, .980, 356), (4, .996, 4)):
        measurement = dict(reason='OK', great=key['great'], candidates=[dict(angle=angle)])
        state = dict(generation=7, input_hold_epoch=2, measurement=measurement)
        rows.append(dict(sequence=sequence, media_time=media, held=True, source_epoch=[3, 1],
                         source_generation=1, state=state))
    second = rows[1]
    if case == 'during_send':
        second['media_time'] = .999
    elif case == 'skipped':
        second['sequence'] = 5
    elif case == 'source_changed':
        second['source_epoch'] = [3, 2]
    elif case == 'hold_changed':
        second['state']['input_hold_epoch'] = 3
    elif case == 'discarded':
        second['state']['measurement_timing'] = {'applied': False}
    elif case == 'ambiguous':
        second['state']['measurement']['candidates'].append(dict(angle=42))
    elif case == 'target_shift':
        second['state']['measurement']['great'] = dict(start=20, width=10)
    result = check_detail([key], rows)['visual_crossing_before_key']
    if case == 'confirmed':
        assert result['offset_ms'] == pytest.approx(-12)
        assert result['bracket_ms'] == pytest.approx([-20, -4])
        assert result['forecast_minus_crossing_ms'] == pytest.approx(2)
        assert result['sequences'] == [3, 4]
    else:
        assert result is None


@pytest.mark.parametrize('case', ['continued', 'crossed_before_keydown', 'paused', 'sequence_gap',
                                  'source_changed', 'generation_changed', 'hold_changed',
                                  'discarded', 'ambiguous', 'target_changed'])
def test_check_detail_reports_motion_beyond_white_after_keydown(case):
    key = dict(kind='KEYDOWN', generation=7, at=1., requested_at=.999,
               great=dict(start=355, width=10))
    rows = []
    for sequence, media, angle in ((3,.996,358),(4,1.008,3),(5,1.016,7),(6,1.026,11)):
        measurement = dict(reason='OK', great=dict(key['great']), candidates=[dict(angle=angle)])
        state = dict(generation=7, input_hold_epoch=2, measurement=measurement)
        rows.append(dict(sequence=sequence, media_time=media, held=True, source_epoch=[3,1],
                         source_generation=1, state=state))
    last = rows[-1]
    if case == 'crossed_before_keydown':
        rows[0]['media_time'] = .986
        rows[1]['media_time'] = .996
    elif case == 'paused':
        last['state']['measurement']['candidates'][0]['angle'] = 7
    elif case == 'sequence_gap':
        last['sequence'] += 1
    elif case == 'source_changed':
        last['source_generation'] += 1
    elif case == 'generation_changed':
        last['state']['generation'] += 1
    elif case == 'hold_changed':
        last['state']['input_hold_epoch'] += 1
    elif case == 'discarded':
        last['state']['measurement_timing'] = {'applied':False}
    elif case == 'ambiguous':
        last['state']['measurement']['candidates'].append(dict(angle=22))
    elif case == 'target_changed':
        last['state']['measurement']['great'] = dict(start=355, width=20)

    evidence = check_detail([key],rows)['continued_motion_after_key']

    if case == 'continued':
        assert evidence['center_crossing_offset_ms'] == pytest.approx(.8)
        assert evidence['crossing_sequences'] == [3,4]
        assert evidence['beyond_white_sequences'] == [5,6]
        assert evidence['motion_observed_through_ms'] == pytest.approx(26)
        assert evidence['needle_center_offset_degrees'] == 11
    else:
        assert evidence is None


@pytest.mark.parametrize('new_diagnostic', [False, True])
def test_check_detail_keeps_measurements_when_the_ring_ended_without_keydown(new_diagnostic):
    target=dict(start=100,width=10)
    events=[dict(kind='BEGIN',generation=3,at=.9,target=target),
            dict(kind='MISSED_END_DIAGNOSTIC',generation=3,at=1.223,last_visible=1.),
            dict(kind='END',generation=3,at=1.223,reason='RING_ENDED')]
    if new_diagnostic:
        events[1]['visibility_loss']=dict(frame_at=1.04,observed_at=1.065,
                                         tracking=dict(plan=dict(press_at=1.15)))
    frames=[dict(sequence=12,media_time=1.,decision_time=1.025,held=True,
                 state=dict(generation=3,measurement=dict(great=target,reason='OK',
                                                               candidates=[dict(angle=84)])))]

    detail=check_detail(events,frames)

    assert detail['keydown_at'] is None
    assert detail['target_center_degrees']==105
    assert detail['timeline_anchor']==('visibility_loss' if new_diagnostic else 'last_visible_frame')
    assert detail['timeline_anchor_at']==(1.04 if new_diagnostic else 1.)
    assert detail['measurements'][0]['source_offset_ms']==pytest.approx(-40 if new_diagnostic else 0)
    assert detail['measurements'][0]['needle_center_offsets_degrees']==[-21]
    assert detail['missed_end_diagnostic']==events[1]


def test_check_detail_anchors_a_rejected_claim_at_the_input_failure():
    events=[dict(kind='BEGIN',generation=3,at=.8,target=dict(start=100,width=10)),
            dict(kind='PRESS_CLAIM',generation=3,at=1.01),
            dict(kind='INPUT_DEADLINE_MISSED',generation=3,at=1.012),
            dict(kind='END',generation=3,at=1.25,reason='RING_ENDED',pressed=True)]
    frames=[dict(sequence=20,media_time=1.,decision_time=1.008,held=True,
                 state=dict(generation=3))]

    detail=check_detail(events,frames)

    assert detail['keydown_at'] is None
    assert detail['timeline_anchor']=='input_rejection'
    assert detail['measurements'][0]['source_offset_ms']==pytest.approx(-12)
    assert detail['events'][2]['offset_ms']==0


def test_partial_final_row_is_reported_without_losing_preceding_evidence(tmp_path):
    path = tmp_path/'events.jsonl'
    path.write_text('{"kind":"BEGIN","generation":1}\n{"kind":"KEY')

    result = summarize(tmp_path)

    assert result['detected_checks'] == 1
    assert result['ignored_partial_log_tails'] == [str(path)]
    path.write_text('{"kind":"BEGIN","generation":1}\n{"kind":"KEY\n')
    with pytest.raises(ValueError, match=r'events.jsonl:2:'):
        summarize(tmp_path)
