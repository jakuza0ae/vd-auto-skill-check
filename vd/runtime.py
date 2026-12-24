"""Independent capture/CV/engine integration. No physical input in dry-run."""
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import statistics
import sys
import time
from time import thread_time_ns
from types import SimpleNamespace

from vd.capture import Frame, PortalCapture, REGION_ROI_OFFSET
from vd.calibration import FreezeObserver, LeadEstimator
from vd.motion import Motion
from vd.engine import Engine, VULKAN_SEED_MIN_SPEED
from vd.dispatch import CAPTURE_RETRY_SECONDS, capture_dispatch_deadline, dispatch
from vd.recording import ConsoleEvents, Recorder, read_recording
from vd.vision import Arc, Detector, Measurement, ScaleFallbackDetector, retained_target


VULKAN_WAIT_NOTICE_SECONDS=3.
RUNTIME_STATUS_INTERVAL_SECONDS=5.


class _NullRecorder:
    """Keep the live decision loop without video encoding or disk writes."""
    def __init__(self):
        self.metadata = {}
        self.dropped = 0

    def event(self, event):
        pass


def console_output_failed(session):
    output=(session.get('performance') or {}).get('console_events') or {}
    return bool(output.get('stalled') or output.get('error'))


def _timing_summary(samples):
    ordered = sorted(samples)
    if not ordered:
        return {"samples": 0, "p50": None, "p95": None, "max": None}
    p95_index = min(len(ordered) - 1, int(len(ordered) * .95))
    return {"samples": len(ordered), "p50": round(statistics.median(ordered), 3),
            "p95": round(ordered[p95_index], 3), "max": round(ordered[-1], 3)}


def _record_sample(samples, name, value, lifetime_max):
    samples.append(value)
    lifetime_max[name]=max(value,lifetime_max.get(name,value))


def _cv_budget_seconds(active_cv_ms, *, windows_capture):
    recent = sorted(list(active_cv_ms)[-32:])
    measured = recent[int(.95 * len(recent))] / 1000 + .001 if recent else .004
    return min(.060 if windows_capture else .012, max(.004, measured))


def _fresh_media_timestamp(frame, at, max_age):
    return frame.media_time is not None and -.002<=at-frame.media_time<=max_age


def _fallback_timer_at(engine, now):
    if (engine.active and not engine.planner.fired and engine.attempt_at is not None
            and engine.last_timestamp is not None
            and now-engine.last_timestamp<=engine.planner.max_age):
        return engine.attempt_at
    return None


def _service_timer_before_cv(engine,capture,sequence,*,mouse,output,cv_budget,stop_at=None,
                             dxgi_frame=None,predicted_only=False):
    """Reserve the last CV-sized slice for a pending, still validated timer.

    Publication retries read only status, never pixels. Every dispatch attempt
    still checks source identity, capture age and the current mouse state.
    """
    plan=engine.planner.current
    now=time.monotonic()
    if (plan is None or plan.press_at-now>cv_budget
            or plan.press_at>plan.valid_until):
        return False
    deadline=min(plan.valid_until,now+cv_budget+.001)
    if predicted_only or (dxgi_frame is not None and plan.timing_mode=='PREDICTED'):
        deadline=min(deadline,max(now,plan.press_at)+CAPTURE_RETRY_SECONDS,plan.latest_press_at)
    if stop_at is not None:
        deadline=min(deadline,stop_at)
    while now<=deadline:
        remaining=plan.press_at-now
        if remaining<=0:
            dispatch(engine,capture,sequence,mouse=mouse,output=output,clock=time.monotonic,
                     same_source_as=dxgi_frame,predicted_only=predicted_only,stop_at=stop_at)
            if (engine.planner.current is not plan or engine.reason!='CAPTURE_WRITING'):
                return True
            if dxgi_frame is not None:
                # The DXGI reader is a Python thread and needs to publish too.
                time.sleep(0)
            now=time.monotonic()
            remaining=.0002
        if now>=deadline:
            break
        # A desktop sleep may overshoot the whole white window. Match capture's
        # bounded fine polling in the final millisecond, only for a pending key.
        if remaining>.001:
            time.sleep(min(remaining-.001,deadline-now))
        now=time.monotonic()
    return True


@dataclass(frozen=True, slots=True)
class _FrameMeasurement:
    measurement: Measurement
    wall_ms: float
    thread_cpu_ms: float
    finished_at: float


def _measure_frame(detector, frame, center):
    started = time.monotonic()
    cpu_started = thread_time_ns()
    measurement = detector.measure(frame.image, frame.media_time, center_hint=center)
    finished_at = time.monotonic()
    return _FrameMeasurement(measurement, (finished_at-started)*1000,
                             (thread_time_ns()-cpu_started)/1e6, finished_at)


def _wait_for_measurement(future, engine, capture, frame, *, mouse, output, stop_at,
                          same_source_as=None):
    """Keep engine ownership on the runtime thread while a measured frame is in flight."""
    plan = engine.planner.current
    stop = min(plan.valid_until, plan.latest_press_at)
    if stop_at is not None:
        stop = min(stop, stop_at)
    dispatched = False
    while True:
        # A completed observation can show ring loss or move the predicted
        # center. Apply it before dispatching a forecast from older pixels.
        if future.done():
            break
        now = time.monotonic()
        if now > stop or engine.planner.current is not plan:
            break
        remaining = plan.press_at - now
        if remaining <= 0:
            if future.done():
                break
            dispatched = dispatch(engine, capture, frame.sequence, mouse=mouse, output=output,
                                  clock=time.monotonic, same_source_as=same_source_as,
                                  predicted_only=True, stop_at=stop_at) is not None
            if engine.reason != 'CAPTURE_WRITING':
                break
            # A late first wake can still be inside GREAT. Only retries on a
            # busy publication are limited to five milliseconds from center.
            stop = min(stop, plan.press_at + CAPTURE_RETRY_SECONDS)
            if now >= stop:
                break
        if remaining > .001:
            # Wake on a completed observation or just before the timer. Most
            # frames finish before the deadline and need no periodic polling.
            try:
                return future.result(timeout=min(remaining-.001, stop-now)), False
            except FutureTimeout:
                continue
        else:
            # Yield to the CV worker and, on Windows, the capture reader.
            time.sleep(max(0, remaining - .0005))
    return future.result(), dispatched


def run_session(*, seconds, synthetic, fps, directory, lead_seconds, lead_uncertainty,
                physical=False, learn_lead=False, recording=True,
                capture_priority=5, variant='baseline', capture_source='monitor',
                normalize_window_scale=False, video_recording=True, capture_factory=None):
    if physical and synthetic:
        raise ValueError('Physical input is forbidden for synthetic capture')
    if learn_lead and not physical:
        raise ValueError('Learning requires physical input observations')
    windows_capture=capture_source=='dxgi'
    vulkan_capture=capture_source=='vulkan'
    seed_confirmed_motion=windows_capture or vulkan_capture
    seed_motion_min_speed=VULKAN_SEED_MIN_SPEED if vulkan_capture else 0
    engine=Engine(lead_seconds=lead_seconds,lead_uncertainty=lead_uncertainty,
                  seed_confirmed_motion=seed_confirmed_motion,seed_motion_min_speed=seed_motion_min_speed,
                  seed_motion_when_imminent=vulkan_capture,recover_single_arc_gap=vulkan_capture)
    detector=None
    reasons=Counter()
    measurement_reasons=Counter()
    nframes=0
    held_frames=0
    skipped=0
    last=-1
    last_dxgi_frame=None
    presses=0
    keydowns=0
    deadline_cv_deferrals=0
    dxgi_stale_before_cv=0
    dxgi_claims_during_cv=0
    dxgi_pre_keydown_deadlines_missed=0
    vulkan_unusable_before_cv=0
    vulkan_cv_overlaps=0
    vulkan_claims_during_cv=0
    mouse=None
    output=None
    capture=None
    mode='run' if physical else 'dry-run'
    held_source=('win32' if windows_capture else 'evdev') if physical else 'assumed_for_dry_run'
    observer=None
    observer_generation=None
    observer_dispatch_lag=0.0
    observer_calibration_applied=False
    estimator=LeadEstimator(0.0,0.0,center_on_typical=vulkan_capture)
    frame_processing_ms=deque(maxlen=600)
    active_frame_processing_ms=deque(maxlen=600)
    active_source_age_ms=deque(maxlen=600)
    active_cv_ms=deque(maxlen=600)
    active_cv_thread_ms=deque(maxlen=600)
    dxgi_accumulated_frames=deque(maxlen=600)
    dxgi_dispatch_parts={name:deque(maxlen=600) for name in (
        'dxgi_schedule_lag_ms','dxgi_pre_keydown_ms','dxgi_sendinput_ms',
        'dxgi_predicted_center_offset_ms',
    )} if windows_capture else {}
    frame_delivery_gap_ms=deque(maxlen=600)
    frame_age_ms=deque(maxlen=600)
    capture_pipe_age_ms=deque(maxlen=600)
    dxgi_capture_parts={name:deque(maxlen=600) for name in (
        'dxgi_present_to_copy_ms','dxgi_copy_to_receive_ms','dxgi_receive_to_publish_ms',
        'dxgi_present_to_acquire_ms','dxgi_acquire_to_copy_ms',
    )} if windows_capture else {}
    capture_worker_cpu_percent=deque(maxlen=600)
    lifetime_max={}
    previous_source_identity=None
    previous_received_time=None
    last_fresh_vulkan_delivery=None
    reported_capture_wait=False
    previous_worker_cpu_time_ns=None
    previous_worker_received_time=None
    last_idle_recorded_at=float('-inf')
    started_wall=time.monotonic()
    started_cpu=time.process_time()
    with ExitStack() as stack:
        if recording:
            recorder=stack.enter_context(Recorder(directory,metadata=dict(
                mode=mode,synthetic=synthetic,variant=variant,requested_fps=fps,
                capture_priority=capture_priority,capture_source=capture_source,
                normalize_window_scale=normalize_window_scale,
                lead_seconds=lead_seconds,lead_uncertainty=lead_uncertainty,
                learn_lead=learn_lead,timing_model="response_plus_dispatch_v1",
                video_sampling=('full_rate_during_check_1fps_while_idle'
                                if video_recording else 'disabled'),
                held_source=held_source,
                seed_confirmed_motion=seed_confirmed_motion,seed_motion_min_speed=seed_motion_min_speed,
                seed_motion_when_imminent=vulkan_capture,
                recover_single_arc_gap=vulkan_capture,
                game_outcome_measured=False),record_video=video_recording))
        else:
            recorder=_NullRecorder()

        console=ConsoleEvents(sys.stdout) if recording and not windows_capture else None
        if console is not None:
            def finish_console():
                result=console.close()
                recorder.metadata.setdefault('performance',{})['console_events']=result
            stack.callback(finish_console)

        def publish_event(event):
            recorder.event(event)
            if console is not None:
                console.submit(event)
            elif not recording:
                print(json.dumps(event),flush=True)

        def timing_components():
            return dict(response_delay=lead_seconds,response_uncertainty=lead_uncertainty,
                dispatch_delay=engine.planner.lead-lead_seconds,
                dispatch_uncertainty=engine.planner.lead_uncertainty-lead_uncertainty,
                estimated_dispatch_delay=estimator.lead,
                estimated_dispatch_uncertainty=estimator.uncertainty,
                learning_enabled=learn_lead)

        def events():
            nonlocal presses,keydowns,observer,observer_generation
            nonlocal observer_dispatch_lag,observer_calibration_applied
            nonlocal dxgi_pre_keydown_deadlines_missed
            for event in engine.take_events():
                event['physical_input']=(None if event['kind']=='INPUT_FAILED'
                                         else event['kind']=='KEYDOWN')
                if event['kind'] in ('PRESS_CLAIM','KEYDOWN'):
                    event['timing_components']=timing_components()
                publish_event(event)
                if event['kind']=='PRESS_CLAIM':
                    presses+=1
                if event['kind']=='INPUT_DEADLINE_MISSED' and windows_capture:
                    dxgi_pre_keydown_deadlines_missed+=1
                if event['kind']=='KEYDOWN':
                    keydowns+=1
                    if windows_capture:
                        parts = (('dxgi_schedule_lag_ms', event['claimed_at']-event['plan']['press_at']),
                                 ('dxgi_pre_keydown_ms', event['requested_at']-event['claimed_at']),
                                 ('dxgi_sendinput_ms', event['at']-event['requested_at']))
                        if event['plan']['timing_mode']=='PREDICTED':
                            parts += (('dxgi_predicted_center_offset_ms',
                                       event['at']-event['plan']['intended_press_at']
                                       -event['timing_components']['dispatch_delay']),)
                        for name, delta in parts:
                            _record_sample(dxgi_dispatch_parts[name], name, delta*1000, lifetime_max)
                    observer_dispatch_lag=max(
                        0.0,event['at']-event['plan']['intended_press_at'])
                    clean_deadline=(abs(event['plan']['press_at']
                                        -event['plan']['intended_press_at'])<=.001)
                    eligible=(event['plan']['timing_mode']=='PREDICTED'
                              and clean_deadline)
                    updated=estimator.observe_dispatch(
                        at=event['at'],dispatch_lag=observer_dispatch_lag,
                        physical=physical,eligible=eligible)
                    observer_calibration_applied=updated and learn_lead
                    if observer_calibration_applied:
                        engine.planner.lead=lead_seconds+estimator.lead
                        engine.planner.lead_uncertainty=lead_uncertainty+estimator.uncertainty
                    if event['prefire_motion'] is not None:
                        observer=FreezeObserver(motion=Motion(**event['prefire_motion']),
                            press_at=event['at'],frame_at=event['frame_at'],
                            great=Arc(**event['great']),
                            good=Arc(**event['good']) if event['good'] else None,
                            chain=event['chain'],late_dispatch=event['outside_target_window'])
                        observer_generation=event['generation']
                if event['kind']=='END' and observer is not None and observer_generation==event['generation']:
                    landing=replace(observer.finish(event['reason']),
                                    dispatch_lag=observer_dispatch_lag)
                    diagnostic=dict(kind='CV_LANDING',at=event['at'],generation=event['generation'],
                        physical_input=False,game_outcome_measured=False,landing=asdict(landing),
                        calibration_reason=estimator.reason,
                        calibration_applied=observer_calibration_applied,
                        estimated_lead=engine.planner.lead,estimated_uncertainty=engine.planner.lead_uncertainty,
                        response_delay=lead_seconds,response_uncertainty=lead_uncertainty,
                        dispatch_delay=estimator.lead,dispatch_uncertainty=estimator.uncertainty)
                    publish_event(diagnostic)
                    observer=None
                    observer_dispatch_lag=0.0
                    observer_calibration_applied=False

        try:
            if capture_factory is None:
                capture=PortalCapture(synthetic=synthetic,fps=fps,
                    priority=capture_priority,source=capture_source,
                    normalize_window_scale=normalize_window_scale)
            else:
                capture=capture_factory()
            capture=stack.enter_context(capture)
            if recording and hasattr(capture,'start_telemetry'):
                capture.start_telemetry(recorder.event)
            first_frame_deadline=time.monotonic()+65 if vulkan_capture else None
            frame=capture.next(timeout=65)
            if first_frame_deadline is not None:
                # The previous consumer's last ROI may remain ready in SHM.
                # Wait for usable pixels before opening input or starting CV.
                discarded=0
                while frame is not None:
                    now=time.monotonic()
                    if _fresh_media_timestamp(frame,now,engine.planner.max_age):
                        recorder.metadata['vulkan_first_frame_age_ms']=(now-frame.media_time)*1000
                        break
                    discarded+=1
                    remaining=first_frame_deadline-now
                    frame=(capture.next(after=frame.sequence,timeout=remaining)
                           if remaining>0 else None)
                recorder.metadata['vulkan_startup_discarded_frames']=discarded
                if frame is None:
                    raise RuntimeError('No fresh Vulkan ROI frame within 65 s')
            if frame is None:
                raise RuntimeError('No first frame')
            source_size=getattr(frame,'source_size',None)
            if source_size is not None:
                recorder.metadata['capture_source_size']=list(source_size)
            ui_scale=float(getattr(capture,'ui_scale',1.0))
            default_offset=REGION_ROI_OFFSET if capture_source=='region' else (0,0)
            detector_options=dict(
                roi_offset=getattr(capture,'detector_roi_offset',default_offset),
                ui_scale=ui_scale, require_prompt=True)
            if windows_capture:
                height, width = frame.image.shape[:2]
                acquisition_center = (width/2, height/2)
                detector_options['acquisition_center'] = acquisition_center
                recorder.metadata['detector_acquisition_center'] = acquisition_center
            alternate_ui_scale=getattr(capture,'alternate_ui_scale',None)
            if alternate_ui_scale is None:
                detector=Detector(**detector_options)
            else:
                detector=ScaleFallbackDetector(alternate_ui_scale,**detector_options)
                recorder.metadata['detector_alternate_ui_scale']=alternate_ui_scale
            recorder.metadata['detector_ui_scale']=ui_scale
            recorder.metadata['detector_require_prompt']=True
            recorder.metadata['capture_frame_size']=[frame.image.shape[1],frame.image.shape[0]]
            if getattr(capture, 'roi', None) is not None:
                recorder.metadata['capture_roi']=list(capture.roi)
            physical_roi=getattr(capture,'physical_roi',None)
            if physical_roi is not None:
                recorder.metadata['capture_physical_roi']=list(physical_roi)
            recorder.metadata['detector_roi_offset']=list(detector.roi_offset)
            started_wall=time.monotonic()
            started_cpu=time.process_time()
            if physical and windows_capture:
                from vd.windows_input import WindowsMouseMonitor, WindowsSpaceOutput
                mouse=stack.enter_context(WindowsMouseMonitor(
                    window_matches_capture=capture.window_matches_capture))
                output=stack.enter_context(WindowsSpaceOutput(mouse))
            elif physical:
                try:
                    from vd.input import MouseMonitor, SpaceOutput
                except ImportError as exc:
                    raise RuntimeError(
                        'Physical input requires the evdev package; '
                        'dry-run and replay remain available.'
                    ) from exc
                mouse=stack.enter_context(MouseMonitor())
                output=stack.enter_context(SpaceOutput())
            cv_worker = stack.enter_context(ThreadPoolExecutor(max_workers=1,
                thread_name_prefix='VD-vision')) if windows_capture or vulkan_capture else None
            until=None if seconds is None else time.monotonic()+seconds
            next_status_at=time.monotonic()+RUNTIME_STATUS_INTERVAL_SECONDS if recording and vulkan_capture else None
            while until is None or time.monotonic()<until:
                if output is not None and output.error:
                    raise RuntimeError('Input failed: '+output.error)
                mouse_state=mouse.snapshot() if mouse is not None else None
                mouse_healthy=mouse_state is None or mouse_state.healthy
                held=mouse_healthy and (mouse_state is None or mouse_state.held)
                hold_epoch=getattr(mouse_state,'hold_epoch',None)
                if held:
                    engine.bind_input_hold(hold_epoch)
                if frame is not None:
                    frame_started=time.perf_counter()
                    tracking_before=engine.active or engine.pending is not None
                    measurement_timing=None
                    raw_measurement=None
                    generation=getattr(frame,'source_generation',None)
                    identity=(getattr(frame,'source_epoch',None),generation)
                    if (previous_source_identity is not None and identity!=(None,None)
                            and previous_source_identity!=identity):
                        engine.cancel('SOURCE_RECREATED',time.monotonic())
                        if observer is not None:
                            observer.tainted='SOURCE_RECREATED'
                    previous_source_identity=identity
                    plan=engine.planner.current
                    # A frame arriving in the final millisecond has no CV result yet.
                    # Service the validated timer before telemetry or worker submission.
                    if (vulkan_capture and held and frame.media_time is not None
                            and plan is not None and plan.timing_mode=='PREDICTED'
                            and _service_timer_before_cv(engine,capture,frame.sequence,
                                mouse=mouse,output=output,stop_at=until,cv_budget=.001,
                                predicted_only=True)):
                        deadline_cv_deferrals+=1
                        events()
                    if windows_capture:
                        last_dxgi_frame=frame
                        pairs=((frame.media_time,frame.copy_completed_time),
                               (frame.copy_completed_time,frame.received_time),
                               (frame.received_time,frame.published_time),
                               (frame.media_time,frame.source_acquired_time),
                               (frame.source_acquired_time,frame.copy_completed_time))
                        for (name,samples),(start,end) in zip(dxgi_capture_parts.items(),pairs):
                            if start is not None and end is not None and end>=start:
                                _record_sample(samples,name,(end-start)*1000,lifetime_max)
                        if frame.source_accumulated_frames is not None:
                            _record_sample(dxgi_accumulated_frames,'dxgi_accumulated_frames',
                                           frame.source_accumulated_frames,lifetime_max)
                    if previous_received_time is not None:
                        _record_sample(frame_delivery_gap_ms,'frame_delivery_gap_ms',
                            max(0,(frame.received_time-previous_received_time)*1000),
                            lifetime_max)
                    if vulkan_capture and _fresh_media_timestamp(frame,frame.received_time,engine.planner.max_age):
                        last_fresh_vulkan_delivery=(frame.received_time,frame.sequence)
                        if reported_capture_wait:
                            engine.emit('CAPTURE_RESUMED',time.monotonic(),sequence=frame.sequence,
                                        received_at=frame.received_time)
                            reported_capture_wait=False
                    previous_received_time=frame.received_time
                    _record_sample(frame_age_ms,'frame_age_ms',
                        max(0,(time.monotonic()-frame.received_time)*1000),lifetime_max)
                    if frame.media_time is not None:
                        _record_sample(capture_pipe_age_ms,'capture_pipe_age_ms',
                            max(0,(frame.received_time-frame.media_time)*1000),lifetime_max)
                    worker_cpu_time_ns=getattr(frame,'worker_cpu_time_ns',None)
                    if worker_cpu_time_ns is None:
                        previous_worker_cpu_time_ns=None
                        previous_worker_received_time=None
                    else:
                        if previous_worker_cpu_time_ns is not None:
                            wall=frame.received_time-previous_worker_received_time
                            cpu=worker_cpu_time_ns-previous_worker_cpu_time_ns
                            if wall>0 and cpu>=0:
                                _record_sample(capture_worker_cpu_percent,
                                    'capture_worker_cpu_percent',cpu/1e9/wall*100,
                                    lifetime_max)
                        previous_worker_cpu_time_ns=worker_cpu_time_ns
                        previous_worker_received_time=frame.received_time
                    skipped+=max(0,frame.sequence-last-1) if last>=0 else 0
                    last=frame.sequence
                    if not held:
                        engine.cancel('LMB_RELEASED' if mouse_healthy else 'MOUSE_UNAVAILABLE',time.monotonic())
                    elif frame.media_time is None:
                        vulkan_unusable_before_cv+=int(vulkan_capture)
                        engine.cancel('NO_MEDIA_TIMESTAMP',time.monotonic())
                    else:
                        plan=engine.planner.current
                        predicted=(plan is not None and plan.timing_mode=='PREDICTED'
                                   and plan.press_at<=plan.valid_until)
                        # A slow CV call can cross the deadline even when it
                        # starts outside the usual pre-dispatch budget.
                        concurrent_cv=cv_worker is not None and predicted
                        # The Portal path has no CV worker. Vulkan falls back
                        # only after applying the new frame's observation.
                        if cv_worker is None and _service_timer_before_cv(engine,capture,last,
                                mouse=mouse,output=output,stop_at=until,
                                cv_budget=_cv_budget_seconds(active_cv_ms,windows_capture=False)):
                            deadline_cv_deferrals+=1
                            events()
                        now=time.monotonic()
                        cv_submitted_at=now
                        measured=None
                        if windows_capture and now-frame.media_time>engine.planner.max_age:
                            dxgi_stale_before_cv+=1
                        elif vulkan_capture and not _fresh_media_timestamp(frame,now,engine.planner.max_age):
                            vulkan_unusable_before_cv+=1
                        elif concurrent_cv:
                            future = cv_worker.submit(_measure_frame, detector, frame, engine.center)
                            measured,serviced = _wait_for_measurement(
                                future,engine,capture,frame,mouse=mouse,output=output,stop_at=until,
                                same_source_as=frame if windows_capture else None)
                            if windows_capture:
                                dxgi_claims_during_cv+=int(serviced)
                            else:
                                vulkan_cv_overlaps+=1
                                vulkan_claims_during_cv+=int(serviced)
                            if serviced:
                                events()
                        else:
                            measured = _measure_frame(detector, frame, engine.center)
                        raw_measurement=(measured.measurement if measured is not None else
                                         Measurement(frame.media_time,None,0,None,None,(),'STALE_FRAME'))
                        m=retained_target(raw_measurement,great=engine.target,good=engine.good,center=engine.center)
                        arm_end=None
                        if hold_epoch is not None:
                            current_mouse=mouse.snapshot()
                            if not current_mouse.healthy:
                                arm_end='MOUSE_UNAVAILABLE'
                            elif not current_mouse.held:
                                arm_end='LMB_RELEASED'
                            elif getattr(current_mouse,'hold_epoch',None)!=hold_epoch:
                                arm_end='LMB_HOLD_CHANGED'
                        now=time.monotonic()
                        session_expired=until is not None and now>=until
                        if session_expired:
                            engine.cancel('STOPPED',now)
                        elif arm_end=='LMB_HOLD_CHANGED':
                            engine.invalidate_tracking(arm_end)
                        elif arm_end is not None:
                            engine.cancel(arm_end,now)
                        else:
                            if observer is not None:
                                if not -.002<=now-m.timestamp<=engine.planner.max_age:
                                    observer.tainted='STALE_FRAME'
                                if measured is not None:
                                    observer.feed(m)
                            if learn_lead and not engine.active and estimator.expire(now):
                                engine.planner.lead=lead_seconds+estimator.lead
                                engine.planner.lead_uncertainty=lead_uncertainty+estimator.uncertainty
                            engine.observe(m,now=now,held=held)
                        tracked_observation=tracking_before or engine.active or engine.pending is not None
                        if not session_expired and arm_end is None:
                            dispatch(engine,capture,last,mouse=mouse,output=output,clock=time.monotonic,
                                     same_source_as=frame if windows_capture else None,stop_at=until)
                        if measured is not None:
                            measurement_timing=dict(submitted_at=cv_submitted_at,finished_at=measured.finished_at,
                                observed_at=now,cv_wall_ms=measured.wall_ms,cv_thread_cpu_ms=measured.thread_cpu_ms,
                                applied=not session_expired and arm_end is None)
                            if arm_end is not None and not session_expired:
                                measurement_timing['discarded_reason']=arm_end
                        measurement_reasons[m.reason]+=1
                        if tracked_observation:
                            if measured is not None:
                                _record_sample(active_cv_ms,'active_cv_ms',measured.wall_ms,lifetime_max)
                                _record_sample(active_cv_thread_ms,'active_cv_thread_ms',measured.thread_cpu_ms,lifetime_max)
                            _record_sample(active_source_age_ms,'active_source_age_ms',
                                max(0,(now-frame.media_time)*1000),lifetime_max)
                    tracked=tracking_before or engine.active or engine.pending is not None
                    record_frame=recording and (tracked or
                        (video_recording and frame.received_time-last_idle_recorded_at>=1))
                    if record_frame:
                        decision_time=time.monotonic()
                        state=engine.snapshot()
                        state['timing_components']=timing_components()
                        if hold_epoch is not None:
                            state['input_hold_epoch']=hold_epoch
                        if held and frame.media_time is not None:
                            state['measurement']=asdict(m)
                            if raw_measurement is not m:
                                state['raw_measurement']=asdict(raw_measurement)
                            if measurement_timing is not None:
                                state['measurement_timing']=measurement_timing
                    reasons[engine.reason]+=1
                    events()
                    if record_frame:
                        recorder.submit(frame,decision_time=decision_time,held=held,
                                        state=state,events=[])
                        if not held or not engine.active:
                            last_idle_recorded_at=frame.received_time
                    processing_ms=(time.perf_counter()-frame_started)*1000
                    _record_sample(frame_processing_ms,'frame_processing_ms',processing_ms,lifetime_max)
                    if held and tracked:
                        _record_sample(active_frame_processing_ms,'active_frame_processing_ms',
                            processing_ms,lifetime_max)
                    nframes+=1
                    held_frames+=int(held)
                else:
                    if held:
                        dispatch(engine,capture,last,mouse=mouse,output=output,clock=time.monotonic,
                                 same_source_as=last_dxgi_frame,stop_at=until)
                    else:
                        engine.cancel('LMB_RELEASED' if mouse_healthy else 'MOUSE_UNAVAILABLE',time.monotonic())
                    events()
                now=time.monotonic()
                if last_fresh_vulkan_delivery is not None and not reported_capture_wait:
                    last_fresh_at,last_fresh_sequence=last_fresh_vulkan_delivery
                    if now-last_fresh_at>=VULKAN_WAIT_NOTICE_SECONDS:
                        engine.emit('CAPTURE_WAITING',now,last_sequence=last_fresh_sequence,
                                    gap_seconds=now-last_fresh_at)
                        reported_capture_wait=True
                        events()
                plan=engine.planner.current
                if until is not None and now>=until:
                    break
                timeout=.020 if until is None else min(.020,until-now)
                dispatch_at=None
                if plan is not None:
                    dispatch_at=plan.press_at
                    timeout=min(timeout,max(0,plan.valid_until-now))
                else:
                    dispatch_at=_fallback_timer_at(engine,now)
                if (next_status_at is not None and now>=next_status_at
                        and (dispatch_at is None or dispatch_at-now>.020)):
                    recorder.event(dict(kind='SOLVER_STATUS',at=now,mode=mode,frames=nframes,
                        held_frames=held_frames,mouse_healthy=mouse_healthy,held=held,
                        measurement_reasons=dict(measurement_reasons),claims=presses,keydowns=keydowns,
                        waiting_for_capture=reported_capture_wait))
                    next_status_at=now+RUNTIME_STATUS_INTERVAL_SECONDS
                if (dispatch_at is not None and dispatch_at<=now
                        and engine.reason in ('CAPTURE_WRITING','NEW_FRAME_PENDING')):
                    if (engine.reason=='CAPTURE_WRITING' and plan is not None
                            and now<min(plan.press_at+CAPTURE_RETRY_SECONDS,
                                        plan.latest_press_at,plan.valid_until)):
                        time.sleep(0)
                    else:
                        # The overdue timer cannot pass the capture gate yet.
                        # Wait for publication or expiry instead of polling at zero timeout.
                        dispatch_at=None
                if dispatch_at is not None:
                    timeout=min(timeout,max(0,dispatch_at-now))
                if hasattr(capture,'set_dispatch_deadline'):
                    if vulkan_capture:
                        latest=capture.latest
                        defer_conversion_until=None
                        if (plan is not None and plan.timing_mode=='PREDICTED' and dispatch_at is not None
                                and latest is not None and latest.media_time is not None):
                            valid_until=min(plan.valid_until,plan.latest_press_at,
                                            capture_dispatch_deadline(engine,latest))
                            if until is not None:
                                valid_until=min(valid_until,until)
                            if dispatch_at<=valid_until:
                                defer_conversion_until=valid_until
                        capture.set_dispatch_deadline(dispatch_at if plan is not None else None,
                                                      defer_conversion_until=defer_conversion_until)
                    else:
                        capture.set_dispatch_deadline(dispatch_at if plan is not None else None)
                frame=capture.next(last,timeout=timeout)
        except BaseException as exc:
            recorder.metadata['runtime_error']=str(exc) or type(exc).__name__
            raise
        finally:
            reason='CAPTURE_LOST' if getattr(capture,'error',None) else 'STOPPED'
            engine.cancel(reason,time.monotonic())
            events()
            recorder.metadata['capture_sequences_skipped']=skipped
            recorder.metadata['measurement_reasons']=dict(measurement_reasons)
            elapsed=max(time.monotonic()-started_wall,1e-9)
            performance=dict(
                frame_processing_ms=_timing_summary(frame_processing_ms),
                active_frame_processing_ms=_timing_summary(active_frame_processing_ms),
                active_source_age_ms=_timing_summary(active_source_age_ms),
                active_cv_ms=_timing_summary(active_cv_ms),
                active_cv_thread_ms=_timing_summary(active_cv_thread_ms),
                frame_delivery_gap_ms=_timing_summary(frame_delivery_gap_ms),
                frame_age_ms=_timing_summary(frame_age_ms),
                capture_pipe_age_ms=_timing_summary(capture_pipe_age_ms),
                capture_worker_cpu_percent=_timing_summary(capture_worker_cpu_percent),
                lifetime_max={key:round(value,3) for key,value in lifetime_max.items()},
                elapsed_seconds=round(elapsed,3),
                main_cpu_percent=round(100*(time.process_time()-started_cpu)/elapsed,1),
                profile_window_frames=frame_processing_ms.maxlen)
            performance['deadline_cv_deferrals']=deadline_cv_deferrals
            if vulkan_capture:
                performance['vulkan_unusable_before_cv']=vulkan_unusable_before_cv
                performance['vulkan_cv_overlaps']=vulkan_cv_overlaps
                performance['vulkan_claims_during_cv']=vulkan_claims_during_cv
            if windows_capture:
                performance['dxgi_stale_before_cv']=dxgi_stale_before_cv
                performance['dxgi_claims_during_cv']=dxgi_claims_during_cv
                performance['dxgi_pre_keydown_deadlines_missed']=dxgi_pre_keydown_deadlines_missed
                performance['dxgi_active_cv_thread_ms']=performance['active_cv_thread_ms']
                performance['dxgi_accumulated_frames']=_timing_summary(dxgi_accumulated_frames)
                performance.update({name:_timing_summary(samples)
                                    for parts in (dxgi_capture_parts, dxgi_dispatch_parts)
                                    for name,samples in parts.items()})
            recorder.metadata['performance']=performance
            recorder.metadata['final_lead_estimate']=dict(lead=estimator.lead,
                uncertainty=estimator.uncertainty,reason=estimator.reason,
                samples=estimator.samples,applied=learn_lead,
                response_delay=lead_seconds,response_uncertainty=lead_uncertainty,
                effective_lead=engine.planner.lead,
                effective_uncertainty=engine.planner.lead_uncertainty)
            if not recording:
                print(json.dumps(dict(kind='PERFORMANCE',**recorder.metadata['performance']),
                                 ensure_ascii=False),flush=True)
    return dict(mode=mode,frames=nframes,claims=presses,physical_presses=keydowns,
                capture_sequences_skipped=skipped,reasons=dict(reasons),
                measurement_reasons=dict(measurement_reasons),
                performance=performance,
                recording=str(directory) if recording else None,
                recording_frames_dropped=recorder.dropped,
                recording_video_error=getattr(recorder,'video_error',None))


def replay(directory):
    manifest=json.loads((Path(directory)/'manifest.json').read_text())
    engine=Engine(lead_seconds=manifest['lead_seconds'],
                  lead_uncertainty=manifest['lead_uncertainty'],
                  seed_confirmed_motion=manifest.get('seed_confirmed_motion',False),
                  seed_motion_min_speed=manifest.get('seed_motion_min_speed',0),
                  seed_motion_when_imminent=manifest.get('seed_motion_when_imminent',False),
                  recover_single_arc_gap=manifest.get('recover_single_arc_gap',False))
    detector_options=dict(roi_offset=tuple(manifest.get('detector_roi_offset',(0,0))))
    if manifest.get('detector_ui_scale',1.0)!=1.0:
        detector_options['ui_scale']=manifest['detector_ui_scale']
    if manifest.get('detector_acquisition_center') is not None:
        detector_options['acquisition_center']=manifest['detector_acquisition_center']
    alternate_ui_scale=manifest.get('detector_alternate_ui_scale')
    detector=(Detector(**detector_options) if alternate_ui_scale is None else
              ScaleFallbackDetector(alternate_ui_scale,**detector_options))
    rows=[]
    events=[]
    previous_decision=None
    previous_row_time=None
    previous_held=True
    previous_source_identity=None
    previous_frame=None
    previous_hold_epoch=None
    timestamp_kind='vulkan_monotonic' if manifest.get('capture_source')=='vulkan' else ''
    capture=SimpleNamespace(cv=nullcontext(), latest=None, stopping=False, error=None,
                            proc=SimpleNamespace(poll=lambda: None))
    mouse_state=SimpleNamespace(held=True, healthy=True, hold_epoch=None)
    mouse=SimpleNamespace(lock=nullcontext(), snapshot=lambda: mouse_state)

    def replay_dispatch(frame, at, held):
        capture.latest=frame
        mouse_state.held=held
        mouse_state.hold_epoch=engine.input_hold_epoch
        dispatch(engine,capture,frame.sequence,mouse=mouse,clock=lambda:at)

    for row,image in read_recording(directory):
        now=row['decision_time']
        if previous_row_time is not None and now<previous_row_time:
            raise ValueError('Non-monotonic recorded decision time')
        previous_row_time=now
        state=row.get('state') or {}
        timing=state.get('measurement_timing') or {}
        if timing.get('applied') is False:
            discarded=timing.get('discarded_reason')
            if discarded in ('LMB_HOLD_CHANGED','LMB_RELEASED','MOUSE_UNAVAILABLE'):
                if discarded=='LMB_HOLD_CHANGED':
                    engine.invalidate_tracking(discarded)
                else:
                    engine.cancel(discarded,now)
                events.extend(engine.take_events())
                rows.append(dict(sequence=row['sequence'],**engine.snapshot()))
                previous_decision=now
                previous_held=False
                previous_frame=None
                continue
            # The live session ended before this completed CV result could
            # affect a decision. Do not extend its timer using that row.
            break
        hold_epoch=state.get('input_hold_epoch')
        held=row['held']
        timestamp=row['media_time']
        identity=(tuple(row['source_epoch']) if row.get('source_epoch') is not None else None,
                  row.get('source_generation'))
        source_changed=(previous_source_identity is not None and identity!=(None,None)
                        and previous_source_identity!=identity)
        hold_changed=previous_hold_epoch is not None and previous_hold_epoch!=hold_epoch
        received=row.get('received_time')
        arrival=min(received,now) if received is not None else now
        consumed=row.get('consumed_time')
        ready=min(max(arrival,consumed),now) if consumed is not None else arrival
        observed=timing.get('observed_at')
        observation_at=(max(ready, min(observed,now)) if observed is not None else now)
        if previous_decision is not None:
            observation_at=max(previous_decision,observation_at)
        frame=Frame(row['sequence'],image,timestamp,arrival,ready,
                    row.get('timestamp_kind') or timestamp_kind,row.get('synthetic',False),None,'')
        if previous_held and previous_frame is not None:
            plan=engine.planner.current
            timer_at=plan.press_at if plan is not None else _fallback_timer_at(engine,previous_decision)
            if timer_at is not None:
                wake=max(previous_decision,timer_at)
                # A fallback can run during capture wait. Only a prediction can
                # be serviced while a new frame is being processed.
                same_input=held and not source_changed and not hold_changed
                if wake<observation_at and (wake<arrival or (plan is not None and same_input)):
                    replay_dispatch(frame if ready<=wake else previous_frame,wake,True)
                    events.extend(engine.take_events())
        if held:
            engine.bind_input_hold(hold_epoch)
        if manifest.get('learn_lead'):
            settings=state
            lead=float(settings['lead_seconds'])
            uncertainty=float(settings['lead_uncertainty'])
            additive=manifest.get('timing_model')=='response_plus_dispatch_v1'
            if not (0<=lead<=(.550 if additive else .300)
                    and 0<=uncertainty<=(.350 if additive else .100)):
                raise ValueError('Invalid recorded lead settings')
            if additive:
                parts=settings['timing_components']
                response=float(parts['response_delay'])
                response_uncertainty=float(parts['response_uncertainty'])
                dispatch_delay=float(parts['dispatch_delay'])
                dispatch_uncertainty=float(parts['dispatch_uncertainty'])
                if not (0<=response<=.300 and 0<=response_uncertainty<=.100
                        and 0<=dispatch_delay<=.250 and 0<=dispatch_uncertainty<=.250
                        and abs(lead-response-dispatch_delay)<1e-9
                        and abs(uncertainty-response_uncertainty-dispatch_uncertainty)<1e-9):
                    raise ValueError('Invalid recorded timing components')
            engine.planner.lead=lead
            engine.planner.lead_uncertainty=uncertainty
        if source_changed:
            engine.cancel('SOURCE_RECREATED',observation_at)
        previous_source_identity=identity
        if alternate_ui_scale is not None and not held:
            engine.cancel('LMB_RELEASED',observation_at)
        elif timestamp is None:
            engine.cancel('NO_MEDIA_TIMESTAMP',observation_at)
        else:
            m=detector.measure(image,timestamp,center_hint=engine.center)
            m=retained_target(m,great=engine.target,good=engine.good,center=engine.center)
            engine.observe(m,now=observation_at,held=held)
            replay_dispatch(frame,observation_at,held)
        events.extend(engine.take_events())
        rows.append(dict(sequence=row['sequence'],**engine.snapshot()))
        previous_decision=observation_at
        previous_held=held
        previous_frame=frame
        previous_hold_epoch=hold_epoch
    if previous_decision is not None:
        engine.cancel('REPLAY_ENDED',previous_decision)
        events.extend(engine.take_events())
    return dict(mode='replay',game_outcome_measured=False,
                counterfactual_after_claim=True,idealized_timer=True,
                input_timing_mode='frame_samples_only',
                lead_schedule='recorded_frame_settings' if manifest.get('learn_lead') else 'fixed_initial',
                source_recording_complete=(manifest.get('complete',False)
                    and manifest.get('capture_sequences_skipped',0)==0),
                source_capture_sequences_skipped=manifest.get('capture_sequences_skipped',0),
                frames=len(rows),claims=sum(e['kind']=='PRESS_CLAIM' for e in events),
                reasons=dict(Counter(r['reason'] for r in rows)),events=events,rows=rows)
