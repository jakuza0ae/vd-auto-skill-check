#!/usr/bin/env python3
"""Compare recorded evidence; CV labels never count as confirmed game verdicts."""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
from typing import NamedTuple


VERDICTS={'GREAT','GOOD','MISS'}


def read_jsonl(path, *, incomplete_logs=None):
    if not path.exists():
        return
    with path.open() as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                if incomplete_logs is not None and not line.endswith('\n'):
                    incomplete_logs.append(str(path))
                    return
                raise ValueError(f'{path}:{line_number}: {exc.msg}') from exc
            yield row


def distribution(values):
    if not values:
        return {'samples':0}
    values=sorted(values)
    return dict(samples=len(values),mean_ms=sum(values)/len(values),
        **{f'p{p}_ms':values[max(0,math.ceil(p/100*len(values))-1)] for p in (50,95,99)},
        max_ms=values[-1])


def stage_timings(rows, stages):
    delays={name:[] for name in stages}
    for row in rows:
        for name,(start,end) in stages.items():
            a,b=row.get(start),row.get(end)
            if isinstance(a,(int,float)) and isinstance(b,(int,float)) and b>=a:
                delays[name].append((b-a)*1000)
    return {name:distribution(values) for name,values in delays.items()}


def dispatch_timings(keys, events, *, output_stage):
    timing=stage_timings(keys, {
        'pre_keydown':('claimed_at','requested_at'),
        output_stage:('requested_at','at'),
    })
    predicted_offsets=[]
    fallbacks=Counter()
    for key in keys:
        plan=key.get('plan',{})
        if plan.get('timing_mode')=='LAST_CHANCE':
            fallbacks[plan.get('fallback_reason') or 'UNKNOWN']+=1
        elif plan.get('timing_mode')=='PREDICTED':
            completed=key.get('at')
            intended=plan.get('intended_press_at')
            compensated=key.get('timing_components',{}).get('dispatch_delay')
            if all(isinstance(value,(int,float)) for value in (completed,intended,compensated)):
                predicted_offsets.append((completed-intended-compensated)*1000)
    return dict(**timing, predicted_center_offset=distribution(predicted_offsets),
        absolute_predicted_center_offset=distribution([abs(offset) for offset in predicted_offsets]),
        last_chance_reasons=dict(fallbacks),
        pre_keydown_deadline_misses=sum(e.get('kind')=='INPUT_DEADLINE_MISSED' for e in events),
        completed_outside_predicted_window=sum(e.get('outside_target_window') is True for e in keys))


def present_intervals(events):
    return _native_telemetry(events)[0]


def _native_telemetry(events):
    """Difference cumulative native counters; discard pre-recording history."""
    previous={}
    previous_roi=None
    builds=set()
    delivery=Counter()
    histogram=[0]*256
    total_ns=0
    segments=0
    for event in events:
        if event.get('kind')!='NATIVE_PRESENT_TIMING':
            continue
        status=event['status']
        timing=status['present_timing']
        present, captures = status.get('frames_presented'), status.get('captures')
        epoch = status['init_timestamp_ns']
        if (status.get('consumer_active') is True and isinstance(epoch, int) and epoch > 0
                and isinstance(present, int) and isinstance(captures, int)):
            identity = (status['pid'], epoch)
            build = status.get('native_source_sha256')
            if build:
                builds.add(build)
            if previous_roi is not None and previous_roi[0] == identity:
                presents_delta = present - previous_roi[1]
                captures_delta = captures - previous_roi[2]
                if presents_delta >= 0 and captures_delta >= 0:
                    delivery['sample_intervals'] += 1
                    delivery['present_calls'] += presents_delta
                    delivery['published_rois'] += captures_delta
            previous_roi = (identity, present, captures)
        else:
            previous_roi = None
        key=(status['pid'],status['init_timestamp_ns'],timing['generation'])
        old=previous.get(key)
        previous[key]=timing
        counts=timing['histogram']
        if len(counts)!=256 or timing['bucket_width_ns']!=1_000_000:
            raise ValueError('Unsupported present timing histogram')
        if old is None:
            continue
        delta=[b-a for a,b in zip(old['histogram'],counts)]
        samples=timing['samples']-old['samples']
        elapsed=timing['sum_ns']-old['sum_ns']
        if any(n<0 for n in delta) or samples<0 or elapsed<0 or sum(delta)!=samples:
            raise ValueError('Non-monotonic native timing counters')
        if not samples:
            continue
        histogram=[a+b for a,b in zip(histogram,delta)]
        total_ns+=elapsed
        segments+=1
    count=sum(histogram)
    result=dict(samples=count,segments=segments,
        measurement='interval_between_vkQueuePresentKHR_calls',
        display_or_gpu_frame_time_measured=False,
        percentile_bucket_ms=1,first_snapshot_excluded=True)
    if count:
        result['mean_ms']=total_ns/count/1e6
        for percentile in (50,95,99):
            rank=math.ceil(percentile/100*count)
            seen=0
            for index,n in enumerate(histogram):
                seen+=n
                if seen>=rank:
                    result[f'p{percentile}_lower_ms']=index
                    result[f'p{percentile}_upper_ms']=index+1 if index<255 else None
                    break
    return result, dict(sample_intervals=delivery['sample_intervals'], present_calls=delivery['present_calls'],
                        published_rois=delivery['published_rois'], native_builds=sorted(builds))


def confirmed_outcomes(path, generations):
    if path is None:
        return dict(confirmed={},unknown=len(generations),great_rate=None)
    verdicts={}
    seen=set()
    with Path(path).open(newline='') as source:
        for row in csv.DictReader(source):
            generation=int(row['generation'])
            label=row['outcome'].strip().upper()
            if generation not in generations or generation in seen:
                raise ValueError(f'Unknown or duplicate generation {generation}')
            seen.add(generation)
            if not label or label=='UNKNOWN':
                continue
            if label not in VERDICTS or not row['evidence'].strip():
                raise ValueError('Each confirmed verdict needs GREAT/GOOD/MISS and evidence')
            verdicts[generation]=label
    counts=Counter(verdicts.values())
    return dict(confirmed=dict(counts),unknown=len(generations)-len(verdicts),
        great_rate=counts['GREAT']/len(verdicts) if verdicts else None)


def elapsed_ms(start, end):
    if isinstance(start, (int, float)) and isinstance(end, (int, float)):
        return (end - start) * 1000
    return None


def angular_offset(angle, center):
    if angle is not None and center is not None:
        return (angle - center + 180) % 360 - 180
    return None


class _NeedleSample(NamedTuple):
    sequence: int
    offset_ms: float
    angle: float
    source: tuple
    geometry_source: str
    white_width: float
    white_end: float


def _visible_needle_sample(row, generation, at, center):
    state = row.get('state') or {}
    measurement = state.get('measurement') or {}
    great = measurement.get('great')
    needles = measurement.get('candidates', [])
    offset_ms = elapsed_ms(at, row.get('media_time'))
    if (offset_ms is None or not -100 <= offset_ms <= 100
            or not isinstance(row.get('sequence'), int) or state.get('generation') != generation
            or row.get('held') is not True or row.get('source_epoch') is None
            or row.get('source_generation') is None or measurement.get('reason') != 'OK'
            or (state.get('measurement_timing') or {}).get('applied') is False
            or not great or len(needles) != 1):
        return None
    width = great['width']
    center_shift = angular_offset(great['start'] + width / 2, center)
    angle = angular_offset(needles[0].get('angle'), center)
    if not abs(center_shift) <= 3 or angle is None or not math.isfinite(angle):
        return None
    source = (row['source_epoch'], row['source_generation'], state.get('input_hold_epoch'))
    return _NeedleSample(row['sequence'], offset_ms, angle, source,
                         measurement.get('great_source', 'MEASURED'), width, center_shift + width / 2)


def _adjacent_forward_motion(first, second):
    span = second.offset_ms - first.offset_ms
    return (second.sequence == first.sequence + 1 and first.source == second.source
            and 0 < span <= 45 and .5 <= second.angle - first.angle <= 2 * span)


def _interpolate_center(first, second):
    fraction = -first.angle / (second.angle - first.angle)
    return first.offset_ms + (second.offset_ms - first.offset_ms) * fraction


def visual_crossing_before_key(rows, key, center):
    """Interpolate a visible center crossing using adjacent pre-input frames."""
    crossing = None
    previous = None
    generation = key.get('generation')
    at = key.get('at')
    requested_at = key.get('requested_at')
    if at is None or requested_at is None or requested_at > at:
        return None
    for row in rows:
        current = _visible_needle_sample(row, generation, at, center)
        if current is not None and (row['media_time'] >= requested_at or abs(current.angle) > 15):
            current = None
        if previous is not None and current is not None:
            if previous.angle <= 0 < current.angle and _adjacent_forward_motion(previous, current):
                crossing = dict(offset_ms=_interpolate_center(previous, current),
                                bracket_ms=[previous.offset_ms, current.offset_ms],
                                sequences=[previous.sequence, current.sequence],
                                geometry_sources=[previous.geometry_source, current.geometry_source])
        previous = current
    if crossing is not None:
        fit = key.get('prefire_motion') or {}
        target = (key.get('plan') or {}).get('target_phase')
        if target is not None and fit.get('speed', 0) > 0 and 'phase' in fit and 'at' in fit:
            forecast_at = fit['at'] + (target - fit['phase']) / fit['speed']
            crossing['forecast_minus_crossing_ms'] = elapsed_ms(at, forecast_at) - crossing['offset_ms']
    return crossing


def _continued_motion_after_key(rows, key, center):
    """Find visible forward motion through the center and beyond the white arc."""
    at = key.get('at')
    requested_at = key.get('requested_at')
    if at is None or requested_at is None or requested_at > at:
        return None
    generation = key.get('generation')
    width = key['great']['width']
    previous = None
    crossing = None
    for row in rows:
        current = _visible_needle_sample(row, generation, at, center)
        if current is not None and (abs(current.angle) > 30 or abs(current.white_width - width) > 3):
            current = None
        if current is None or previous is None or not _adjacent_forward_motion(previous, current):
            crossing = None
        elif -15 <= previous.angle <= 0 < current.angle <= 15:
            offset_ms = _interpolate_center(previous, current)
            if offset_ms >= 0:
                crossing = dict(center_crossing_offset_ms=offset_ms,
                                crossing_bracket_ms=[previous.offset_ms, current.offset_ms],
                                crossing_sequences=[previous.sequence, current.sequence])
        elif (crossing is not None and previous.angle > max(width / 2, previous.white_end)
              and current.angle > max(width / 2, current.white_end)):
            return dict(**crossing, beyond_white_sequences=[previous.sequence, current.sequence],
                        motion_observed_through_ms=current.offset_ms,
                        needle_center_offset_degrees=current.angle)
        previous = current
    return None


def check_detail(events, frames):
    key = next((event for event in events if event['kind'] == 'KEYDOWN'), {})
    beginning = next((event for event in events if event['kind'] == 'BEGIN'), {})
    ending = next((event for event in events if event['kind'] == 'END'), {})
    missed = next((event for event in events if event['kind'] == 'MISSED_END_DIAGNOSTIC'), None)
    claim = next((event for event in events if event['kind'] == 'PRESS_CLAIM'), {})
    rejected = next((event for event in events if event['kind'] in
                     ('INPUT_DEADLINE_MISSED', 'INPUT_BUSY', 'INPUT_DISARMED', 'INPUT_FAILED')), {})
    at = key.get('at')
    loss = (missed or {}).get('visibility_loss') or {}
    anchors = (('keydown', at), ('input_rejection', rejected.get('at')),
               ('press_claim', claim.get('at')), ('visibility_loss', loss.get('frame_at')),
               ('last_visible_frame', (missed or {}).get('last_visible')),
               ('ring_end', ending.get('at')), ('ring_begin', beginning.get('at')))
    anchor, anchor_at = next(((name, value) for name, value in anchors if value is not None), (None, None))
    capture_frame_at = key.get('capture_frame_at')
    capture_timestamp_source = None
    if capture_frame_at is not None:
        capture_timestamp_source = 'dispatch_checked_frame'
    elif key.get('frame_at') is not None:
        capture_frame_at = key['frame_at']
        capture_timestamp_source = 'legacy_frame_at'
    plan = key.get('plan', {})
    great = key.get('great') or beginning.get('target')
    center = (great['start'] + great['width'] / 2) % 360 if great else None
    measurements = []
    nearby_rows = []
    for row in frames:
        source_offset = elapsed_ms(anchor_at, row.get('media_time'))
        if source_offset is None or abs(source_offset) > 100:
            continue
        nearby_rows.append(row)
        state = row.get('state') or {}
        measurement = state.get('measurement') or {}
        measured_great = measurement.get('great')
        observed_center = (measured_great['start'] + measured_great['width'] / 2
                           if measured_great else None)
        timing = state.get('measurement_timing') or {}
        frame_plan = state.get('plan') or {}
        received_at = row.get('received_time')
        consumed_at = row.get('consumed_time')
        measurements.append(dict(sequence=row.get('sequence'),
            generation=state.get('generation'),
            source_offset_ms=source_offset,
            capture_received_offset_ms=elapsed_ms(anchor_at, received_at),
            capture_handoff_ms=elapsed_ms(received_at, consumed_at),
            cv_submission_delay_ms=elapsed_ms(consumed_at, timing.get('submitted_at')),
            decision_offset_ms=elapsed_ms(anchor_at, row.get('decision_time')),
            predicted_press_offset_ms=(elapsed_ms(anchor_at, frame_plan.get('press_at'))
                                       if frame_plan.get('timing_mode') == 'PREDICTED' else None),
            cv_finished_offset_ms=elapsed_ms(anchor_at, timing.get('finished_at')),
            cv_available_offset_ms=elapsed_ms(anchor_at, timing.get('observed_at')),
            cv_ready_to_observation_ms=elapsed_ms(timing.get('finished_at'), timing.get('observed_at')),
            cv_wall_ms=timing.get('cv_wall_ms'),
            cv_thread_cpu_ms=timing.get('cv_thread_cpu_ms'),
            measurement_applied=timing.get('applied'),
            measurement_reason=measurement.get('reason'),
            observed_target_shift_degrees=angular_offset(observed_center, center),
            needle_center_offsets_degrees=[
                angular_offset(needle['angle'], center) for needle in measurement.get('candidates', [])
            ] if center is not None else []))
    landings = [event['landing'] for event in events if event['kind'] == 'CV_LANDING']
    return dict(
        keydown_at=at,
        timeline_anchor=anchor,
        timeline_anchor_at=anchor_at,
        missed_end_diagnostic=missed,
        keydowns=sum(event['kind'] == 'KEYDOWN' for event in events),
        target_center_degrees=center,
        target_width_degrees=great['width'] if great else None,
        timing_mode=plan.get('timing_mode'),
        fallback_reason=plan.get('fallback_reason'),
        scheduled_keydown_offset_ms=elapsed_ms(plan.get('press_at'), at),
        latest_keydown_offset_ms=elapsed_ms(plan.get('latest_press_at'), at),
        wake_lag_ms=elapsed_ms(plan.get('press_at'), key.get('claimed_at')),
        pre_keydown_ms=elapsed_ms(key.get('claimed_at'), key.get('requested_at')),
        output_ms=elapsed_ms(key.get('requested_at'), at),
        capture_age_at_keydown_ms=elapsed_ms(capture_frame_at, at),
        capture_frame_sequence=key.get('capture_frame_sequence'),
        capture_timestamp_source=capture_timestamp_source,
        motion_age_at_keydown_ms=elapsed_ms((key.get('prefire_motion') or {}).get('at'), at),
        visual_crossing_before_key=(visual_crossing_before_key(nearby_rows,key,center)
                                    if center is not None else None),
        continued_motion_after_key=(_continued_motion_after_key(nearby_rows, key, center)
                                    if center is not None else None),
        events=[dict(kind=event['kind'], at=event.get('at'), offset_ms=elapsed_ms(anchor_at, event.get('at')),
                     reason=event.get('reason')) for event in events],
        cv_landings=[dict(label=landing.get('label'), reason=landing.get('reason'),
                          center_offset_degrees=angular_offset(landing.get('angle'), center))
                     for landing in landings],
        measurements=measurements)


def summarize(directory, outcomes=None, native_events=None, *, detail_generations=()):
    directory=Path(directory)
    if not (directory/'events.jsonl').is_file():
        raise FileNotFoundError(directory/'events.jsonl')
    incomplete_logs = []
    events = []

    def native_snapshots():
        for row in read_jsonl(directory/'events.jsonl', incomplete_logs=incomplete_logs):
            if row.get('kind') == 'NATIVE_PRESENT_TIMING':
                if native_events is None:
                    yield row
            else:
                events.append(row)

    presentation, delivery = _native_telemetry(native_snapshots())
    if native_events is not None:
        presentation, delivery = _native_telemetry(read_jsonl(Path(native_events), incomplete_logs=incomplete_logs))
    frames = list(read_jsonl(directory/'frames.jsonl', incomplete_logs=incomplete_logs))
    manifest_path=directory/'manifest.json'
    manifest=json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    begins={e['generation'] for e in events if e.get('kind')=='BEGIN'}
    keys=[e for e in events if e.get('kind')=='KEYDOWN']
    generations=begins|{e['generation'] for e in keys}
    capture_source=manifest.get('capture_source')
    dxgi=capture_source=='dxgi' or any(
        row.get('timestamp_kind')=='dxgi-desktop-present-qpc' for row in frames)
    vulkan=capture_source=='vulkan' or any(
        row.get('timestamp_kind')=='vulkan_monotonic' for row in frames)
    capture_stages={'source_age':('media_time','decision_time')}
    if dxgi:
        capture_stages.update(present_to_acquire=('media_time','source_acquired_time'),
            acquire_to_copy=('source_acquired_time','copy_completed_time'),
            copy_to_receive=('copy_completed_time','received_time'),
            receive_to_publish=('received_time','published_time'),
            publish_to_decision=('published_time','decision_time'))
    else:
        capture_stages.update(gpu_copy_completion=('media_time','copy_completed_time'),
            publication=('copy_completed_time','published_time'),
            reader_delivery=('published_time','received_time'))
    if capture_source is None:
        capture_source = 'dxgi' if dxgi else 'vulkan' if vulkan else None
    result=dict(recording=str(directory),variant=manifest.get('variant'),capture_source=capture_source,
        source_sha256=manifest.get('source_sha256'),detected_checks=len(begins),
        keydowns=len(keys),intended_targets=dict(Counter(e.get('plan',{}).get('target_grade','UNKNOWN') for e in keys)),
        cv_predictions=dict(Counter(e.get('landing',{}).get('label','UNKNOWN') for e in events if e.get('kind')=='CV_LANDING')),
        game_outcomes=confirmed_outcomes(outcomes,generations),
        capture_timing=stage_timings(frames,capture_stages),
        present_intervals=presentation,
        telemetry_rows=len(frames),recording_complete=manifest.get('complete'),
        recording_state=manifest.get('recording_state'),writer_complete=manifest.get('writer_complete'),
        interrupted=manifest.get('interrupted'),
        manifest_present=manifest_path.is_file(),ignored_partial_log_tails=incomplete_logs,
        end_reasons=dict(Counter(e.get('reason') for e in events if e.get('kind')=='END')),
        events_dropped=manifest.get('events_dropped'),telemetry_dropped=manifest.get('frames_dropped'))
    if dxgi:
        performance=manifest.get('performance',{})
        result.update(windows_dispatch=dispatch_timings(keys,events,output_stage='sendinput'),
            windows_runtime_timing={name:value for name,value in performance.items()
                if name.startswith('dxgi_') or name in ('active_cv_ms','active_source_age_ms')})
    elif vulkan:
        result['vulkan_dispatch']=dispatch_timings(keys,events,output_stage='uinput')
        result['vulkan_native_roi_delivery']=delivery
        result['vulkan_solver_status']=next((event for event in reversed(events)
                                             if event.get('kind')=='SOLVER_STATUS'),None)
    if detail_generations:
        result['check_details'] = {
            str(generation): check_detail(
                [event for event in events if event.get('generation') == generation], frames)
            if generation in generations else None for generation in detail_generations
        }
    return result


def write_outcome_template(directory, output):
    events=read_jsonl(Path(directory)/'events.jsonl', incomplete_logs=[])
    generations=sorted({e['generation'] for e in events if e.get('kind') in ('BEGIN','KEYDOWN')})
    with Path(output).open('x',newline='') as target:
        writer=csv.writer(target)
        writer.writerow(['generation','outcome','evidence'])
        writer.writerows((generation,'UNKNOWN','') for generation in generations)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before',type=Path)
    parser.add_argument('after',type=Path,nargs='?')
    parser.add_argument('--write-outcome-template',type=Path)
    parser.add_argument('--outcomes-before',type=Path)
    parser.add_argument('--outcomes-after',type=Path)
    parser.add_argument('--native-before',type=Path)
    parser.add_argument('--native-after',type=Path)
    parser.add_argument('--check-generation', type=int, action='append', default=[],
                        help='Include events and measured needle offsets near keydown for this generation')
    args=parser.parse_args()
    if args.write_outcome_template:
        if args.after is not None:
            parser.error('Template export takes only one recording')
        write_outcome_template(args.before,args.write_outcome_template)
        return
    if args.after is None:
        if args.outcomes_after is not None or args.native_after is not None:
            parser.error('After-run data requires a second recording')
        result=summarize(args.before,args.outcomes_before,args.native_before,
                         detail_generations=args.check_generation)
    else:
        result=dict(before=summarize(args.before,args.outcomes_before,args.native_before,
                                     detail_generations=args.check_generation),
                    after=summarize(args.after,args.outcomes_after,args.native_after,
                                    detail_generations=args.check_generation),
                    comparable_scene_and_settings_verified=False)
    print(json.dumps(result,indent=2,allow_nan=False))


if __name__=='__main__':
    main()
