#!/usr/bin/env python3
"""Benchmark solver decisions on cached observations before historical input."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.compare_solver_sessions import read_jsonl
from vd.engine import Engine, VULKAN_SEED_MIN_SPEED
from vd.motion import delta
from vd.planning import DEFAULT_RESPONSE_DELAY_SECONDS
from vd.recording import source_digest
from vd.vision import Arc, Measurement, Needle, retained_target, same_arc


@dataclass(frozen=True)
class Sample:
    at: float
    measurement: Measurement
    source: tuple


def _decode_measurement(data):
    return Measurement(data['timestamp'], tuple(data['center']) if data['center'] else None,
        data['prompt_score'], Arc(**data['great']) if data['great'] else None,
        Arc(**data['good']) if data['good'] else None,
        tuple(Needle(**item) for item in data['candidates']), data['reason'],
        data.get('great_source', 'MEASURED'))


def _sample(row, cutoff, omitted):
    state = row.get('state') or {}
    timing = state.get('measurement_timing') or {}
    if timing.get('applied') is False or row.get('held') is not True:
        omitted['not_applied_or_disarmed'] += 1
        return None
    available = timing.get('observed_at', row.get('decision_time'))
    data = state.get('raw_measurement') or state.get('measurement')
    source_time = row.get('media_time')
    if (not data or not all(isinstance(value, (int, float)) and math.isfinite(value)
                            for value in (available, source_time, data.get('timestamp')))
            or abs(data['timestamp']-source_time)>1e-6):
        omitted['missing_or_invalid_observation'] += 1
        return None
    if max(available, source_time)>=cutoff:
        omitted['at_or_after_historical_input'] += 1
        return None
    if source_time > available + .002:
        omitted['future_timestamp'] += 1
        return None
    epoch = row.get('source_epoch')
    source = (tuple(epoch) if epoch is not None else None, row.get('source_generation'))
    return Sample(available, _decode_measurement(data), source)


def _clean_angle(sample, target):
    measurement = sample.measurement
    if (measurement.center is not None and measurement.prompt_score>=.80
            and measurement.great_source=='MEASURED' and measurement.great is not None
            and same_arc(measurement.great, target) and len(measurement.candidates)==1):
        return measurement.candidates[0].angle
    return None


def _advance_timer(engine, now, boundary, *, vulkan):
    plan = engine.planner.current
    scheduled = plan.press_at if plan is not None else engine.attempt_at
    if scheduled is None:
        return None
    wake = max(now, scheduled)
    if wake>=boundary or engine.last_timestamp is None:
        return None
    max_age = engine.capture_max_age() if vulkan else engine.planner.max_age
    if wake-engine.last_timestamp>max_age:
        engine.invalidate_tracking('STALE_FRAME')
        return None
    return engine.poll(wake)


def _run_check(samples, cutoff, target, manifest, omitted):
    # The recorded response setting is fixed for this check. Archived learned
    # dispatch delays cannot be reused to predict this virtual timer's delay.
    vulkan = manifest.get('capture_source')=='vulkan'
    engine = Engine(lead_seconds=manifest.get('lead_seconds', DEFAULT_RESPONSE_DELAY_SECONDS),
                    lead_uncertainty=manifest.get('lead_uncertainty', .020),
                    seed_confirmed_motion=vulkan or manifest.get('seed_confirmed_motion', False),
                    seed_motion_min_speed=VULKAN_SEED_MIN_SPEED if vulkan else 0,
                    seed_motion_when_imminent=vulkan,recover_single_arc_gap=vulkan)
    times = [sample.measurement.timestamp for sample in samples]
    errors = []
    claim = None
    previous_source = None
    for index, sample in enumerate(samples):
        measurement = sample.measurement
        if previous_source is not None and sample.source!=previous_source:
            engine.cancel('SOURCE_RECREATED', sample.at)
        previous_source = sample.source
        measurement = retained_target(measurement, great=engine.target,
                                      good=engine.good, center=engine.center)
        engine.observe(measurement, now=sample.at)
        # Query the model before looking at a later frame. A holdout needs to
        # have been captured after this observation was available to the solver.
        fit = engine.motion.estimate
        if (fit is None or fit.at!=measurement.timestamp or engine.target is None
                or not same_arc(engine.target, target) or _clean_angle(sample, target) is None):
            omitted['no_clean_current_fit'] += 1
        else:
            next_index = bisect_left(times, max(fit.at+.022, math.nextafter(sample.at, math.inf)),
                                     lo=index+1)
            if next_index==len(samples) or times[next_index]-fit.at>.042:
                omitted['no_future_frame_in_window'] += 1
            else:
                holdout = samples[next_index]
                angle = _clean_angle(holdout, target)
                if (angle is None or holdout.source!=sample.source
                        or math.dist(holdout.measurement.center, measurement.center)>3
                        or not -.002<=holdout.at-times[next_index]<=engine.planner.max_age
                        or holdout.at<=sample.at):
                    omitted['unclean_holdout'] += 1
                else:
                    errors.append((delta(fit.phase_at(times[next_index]), angle),
                                   fit.speed, engine.motion.reason))
        if claim is None:
            boundary = samples[index+1].at if index+1<len(samples) else cutoff
            # A different source was detected only after reading its next frame.
            # The virtual timer cannot establish same-source continuity there.
            if index+1==len(samples) or samples[index+1].source==sample.source:
                claim = _advance_timer(engine, sample.at, boundary, vulkan=vulkan)
    return errors, claim


def _error_summary(errors):
    ordered = sorted(map(abs, errors))
    if not ordered:
        return dict(samples=0)
    return dict(samples=len(errors), mean_signed_degrees=sum(errors)/len(errors),
                p50_absolute_degrees=ordered[math.ceil(.50*len(ordered))-1],
                p95_absolute_degrees=ordered[math.ceil(.95*len(ordered))-1],
                max_absolute_degrees=ordered[-1])


def _forecast_report(errors):
    by_reason = defaultdict(list)
    fast_by_reason = defaultdict(list)
    for error, speed, reason in errors:
        by_reason[reason].append(error)
        if speed>=800:
            fast_by_reason[reason].append(error)
    return dict(visual_forecast=_error_summary([error for error, _, _ in errors]),
                fast_visual_forecast=_error_summary([error for error, speed, _ in errors if speed>=800]),
                forecast_by_motion_reason={reason: _error_summary(group)
                                          for reason, group in sorted(by_reason.items())},
                fast_forecast_by_motion_reason={reason: _error_summary(group)
                                               for reason, group in sorted(fast_by_reason.items())})


def _benchmark_recording(directory):
    directory = Path(directory)
    manifest_path = directory/'manifest.json'
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    if manifest.get('recording_state')=='started':
        raise ValueError(f'{directory}: snapshot or finish the open recording before benchmarking')
    frames_path = directory/'frames.jsonl'
    events_path = directory/'events.jsonl'
    for path in (frames_path, events_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    beginnings = set()
    targets = {}
    ring_ends = {}
    claims = {}
    keys = defaultdict(list)
    for event in read_jsonl(events_path):
        kind = event.get('kind')
        generation = event.get('generation')
        if kind=='BEGIN':
            beginnings.add(generation)
            if event.get('target'):
                targets[generation] = Arc(**event['target'])
        elif kind=='PRESS_CLAIM':
            claims.setdefault(generation, event['at'])
        elif kind=='KEYDOWN':
            keys[generation].append(event)
        elif kind=='END' and event.get('reason')=='RING_ENDED' and event.get('pressed') is False:
            ring_ends[generation] = event['at']
    cuts = {generation: min(rows[0]['at'], claims.get(generation, rows[0]['at']))
            for generation, rows in keys.items() if len(rows)==1 and rows[0].get('great')}
    missed_cuts = {generation: cutoff for generation, cutoff in ring_ends.items()
                   if generation in targets and generation not in keys and generation not in claims}
    traces = defaultdict(list)
    missed_traces = defaultdict(list)
    missed_omitted = Counter()
    interrupted = set()
    missed_hold_epochs = {}
    omitted = Counter()
    for row in read_jsonl(frames_path):
        state = row.get('state') or {}
        generation = state.get('generation')
        if generation in cuts:
            trace, cutoff, exclusions = traces[generation], cuts[generation], omitted
        elif generation in missed_cuts and generation not in interrupted:
            hold_epoch = state.get('input_hold_epoch')
            original_epoch = missed_hold_epochs.setdefault(generation, hold_epoch)
            discard = (state.get('measurement_timing') or {}).get('discarded_reason')
            if (row.get('held') is not True or hold_epoch != original_epoch
                    or discard in ('LMB_RELEASED', 'LMB_HOLD_CHANGED', 'MOUSE_UNAVAILABLE')):
                interrupted.add(generation)
                continue
            trace, cutoff, exclusions = missed_traces[generation], missed_cuts[generation], missed_omitted
        else:
            continue
        sample = _sample(row, cutoff, exclusions)
        if sample is None:
            continue
        if trace and (sample.at<trace[-1].at
                      or sample.measurement.timestamp<=trace[-1].measurement.timestamp):
            exclusions['out_of_order'] += 1
            continue
        trace.append(sample)
    errors = []
    virtual = Counter()
    for generation, cutoff in cuts.items():
        if not traces[generation]:
            virtual['no_preinput_frames'] += 1
            continue
        target = Arc(**keys[generation][0]['great'])
        scores, claim = _run_check(traces[generation], cutoff, target, manifest, omitted)
        errors.extend(scores)
        if claim is None:
            virtual['censored_at_historical_input'] += 1
        elif abs(delta(claim.target_phase, target.center))>3:
            virtual['different_target'] += 1
        else:
            virtual[claim.timing_mode] += 1
    missed = Counter()
    missed_claims = []
    for generation in missed_cuts:
        samples = missed_traces[generation]
        if len(samples) < 2:
            missed['insufficient_observations'] += 1
            continue
        # Do not invent a wake after the last evidence of the held check.
        target = targets[generation]
        _, claim = _run_check(samples, samples[-1].at, target, manifest, missed_omitted)
        if claim is None:
            missed['no_virtual_claim'] += 1
        elif abs(delta(claim.target_phase, target.center))>3:
            missed['different_target'] += 1
        else:
            missed[claim.timing_mode] += 1
            missed_claims.append(dict(generation=generation, press_at=claim.press_at,
                timing_mode=claim.timing_mode, fallback_reason=claim.fallback_reason,
                last_observation_at=samples[-1].at))
    result = dict(recording=str(directory), source_sha256=manifest.get('source_sha256'),
                  checks=len(beginnings | keys.keys()), checks_without_keydown=len(beginnings-keys.keys()),
                  checks_without_usable_cutoff=len(keys)-len(cuts), eligible_checks=len(cuts),
                  preinput_observations=sum(map(len, traces.values())), omitted=dict(omitted),
                  virtual_first_claims=dict(virtual),
                  missed_ring_virtual_claims=dict(missed), missed_ring_candidates=missed_claims,
                  game_outcome_measured=False,
                  **_forecast_report(errors))
    return result, errors


def benchmark(directory):
    return _benchmark_recording(directory)[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('recordings', type=Path, nargs='+')
    args = parser.parse_args()
    sessions = []
    errors = []
    totals = Counter()
    omitted = Counter()
    virtual = Counter()
    missed = Counter()
    for directory in args.recordings:
        session, observations = _benchmark_recording(directory)
        sessions.append(session)
        errors.extend(observations)
        totals.update({name: session[name] for name in ('checks', 'checks_without_keydown',
            'checks_without_usable_cutoff', 'eligible_checks', 'preinput_observations')})
        omitted.update(session['omitted'])
        virtual.update(session['virtual_first_claims'])
        missed.update(session['missed_ring_virtual_claims'])
    print(json.dumps(dict(scope='pre_historical_claim_cached_cv',
        forecast_horizon_ms=[22,42], fast_fit_min_speed_degrees_per_second=800,
        timer_model='idealized_single_check',
        candidate_source_sha256=source_digest(), game_outcome_measured=False,
        summary=dict(**totals, omitted=dict(omitted), virtual_first_claims=dict(virtual),
                     missed_ring_virtual_claims=dict(missed),
                     **_forecast_report(errors)), sessions=sessions), indent=2))


if __name__=='__main__':
    main()
