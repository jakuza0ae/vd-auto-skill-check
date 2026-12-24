"""Final dispatch gate for the single-owner runtime.

Locks publication of capture and mouse state only across the final check and
keydown. CV and recording must never run under these locks. This bounds races
with already published observations; it cannot make OS event delivery atomic.
"""
from contextlib import nullcontext
from dataclasses import asdict
import math
import time

from .input_state import InputDeadlineMissed, InputDisarmed, InputPulseBusy


CAPTURE_RETRY_SECONDS = .005


def capture_dispatch_deadline(engine, frame):
    max_age = engine.planner.max_age
    if getattr(frame,'timestamp_kind',None) == 'vulkan_monotonic':
        max_age = engine.capture_max_age()
    return frame.media_time + max_age


def dispatch(engine, capture, sequence, *, mouse=None, output=None, clock=time.monotonic,
             same_source_as=None, predicted_only=False, stop_at=None):
    if output is not None and mouse is None:
        raise ValueError('Physical input requires a mouse monitor')
    with capture.cv:
        now=clock()
        if stop_at is not None and now>=stop_at:
            return None
        if capture.stopping or capture.error or capture.proc.poll() is not None:
            engine.cancel('CAPTURE_LOST',now)
            return None
        frame=capture.latest
        prediction_current=getattr(capture,'prediction_current',None)
        plan=engine.planner.current
        if plan is not None and now>plan.valid_until:
            engine.invalidate_tracking('OBSERVATION_EXPIRED')
            return None
        retry_deadline=None
        if plan is not None and plan.version==engine.publication_blocked_version:
            retry_deadline=min(plan.press_at+CAPTURE_RETRY_SECONDS,plan.latest_press_at)
            if now>retry_deadline:
                engine.reason='NEW_FRAME_PENDING'
                return None
        # A validated DXGI timer may outlive the publication of its frame.
        # New pixels only confirm the capture source, never change the plan.
        same_source_timer=(same_source_as is not None and frame is not None
            and frame.sequence>sequence and same_source_as.sequence==sequence
            and same_source_as.source_epoch is not None
            and (frame.source_epoch,frame.source_generation)==
                (same_source_as.source_epoch,same_source_as.source_generation)
            and plan is not None and plan.timing_mode=='PREDICTED'
            and plan.press_at<=now<=min(plan.valid_until,plan.latest_press_at))
        if frame is None or (frame.sequence!=sequence and not same_source_timer):
            engine.reason='NEW_FRAME_PENDING'
            return None
        def prediction_ready():
            if prediction_current is None or prediction_current(frame):
                return True
            busy=getattr(capture,'prediction_busy',lambda:False)()
            if (busy and plan is not None and plan.timing_mode=='PREDICTED'
                    and clock()>=plan.press_at):
                engine.publication_blocked_version=plan.version
            engine.reason='CAPTURE_WRITING' if busy else 'NEW_FRAME_PENDING'
            return False
        if not prediction_ready():
            return None
        if output is not None and (frame.synthetic or
                                   (same_source_timer and same_source_as.synthetic)):
            engine.cancel('SYNTHETIC_INPUT_FORBIDDEN',now)
            raise ValueError('Physical input is forbidden for synthetic capture')
        if frame.media_time is None or not -.002<=now-frame.media_time<=engine.planner.max_age:
            engine.invalidate_tracking('STALE_FRAME')
            return None
        with mouse.lock if mouse is not None else nullcontext():
            state=mouse.snapshot() if mouse is not None else None
            if state is not None and not state.healthy:
                engine.cancel('MOUSE_UNAVAILABLE',clock())
                return None
            held=state.held if state is not None else True
            if (held and engine.input_hold_epoch is not None
                    and getattr(state,'hold_epoch',None)!=engine.input_hold_epoch):
                engine.invalidate_tracking('LMB_HOLD_CHANGED')
                return None
            if not prediction_ready():
                return None
            claim_at=clock()
            if stop_at is not None and claim_at>=stop_at:
                return None
            if retry_deadline is not None and claim_at>retry_deadline:
                engine.reason='NEW_FRAME_PENDING'
                return None
            if (same_source_timer or predicted_only) and (plan is None or
                    plan.timing_mode!='PREDICTED' or claim_at>min(plan.valid_until,plan.latest_press_at)):
                return None
            if claim_at-frame.media_time>engine.planner.max_age:
                engine.invalidate_tracking('STALE_FRAME')
                return None
            capture_valid_until=frame.media_time+engine.planner.max_age
            due_at=plan.press_at if plan is not None else engine.attempt_at
            if held and not engine.planner.fired and due_at is not None and claim_at>=due_at:
                capture_valid_until=capture_dispatch_deadline(engine,frame)
                if claim_at>capture_valid_until:
                    engine.invalidate_tracking('CAPTURE_STALLED')
                    engine.emit('CAPTURE_STALLED',claim_at,frame_at=frame.media_time,
                                received_at=frame.received_time,press_at=due_at)
                    return None
            plan=engine.poll(claim_at,held=held,capture_alive=True)
            if plan is None:
                return None
            if output is not None:
                pulse_before=getattr(output,'pulse_before',None)
                deadline=min(capture_valid_until,plan.valid_until,plan.latest_press_at)
                if retry_deadline is not None:
                    deadline=min(deadline,retry_deadline)
                if stop_at is not None:
                    deadline=min(deadline,math.nextafter(stop_at,-math.inf))
                try:
                    if pulse_before is None:
                        keydown=output.pulse()
                    else:
                        keydown=pulse_before(deadline)
                except InputDeadlineMissed:
                    engine.emit('INPUT_DEADLINE_MISSED',clock(),deadline=deadline,plan=asdict(plan))
                    engine.reason='INPUT_DEADLINE_MISSED'
                    return None
                except InputPulseBusy:
                    engine.emit('INPUT_BUSY',clock(),plan=asdict(plan))
                    engine.reason='INPUT_BUSY'
                    return None
                except InputDisarmed as exc:
                    engine.emit('INPUT_DISARMED',clock(),error=str(exc),plan=asdict(plan))
                    engine.cancel('INPUT_DISARMED',clock())
                    return None
                except BaseException as exc:
                    engine.emit('INPUT_FAILED',clock(),error=str(exc),plan=asdict(plan))
                    engine.cancel('INPUT_FAILED',clock())
                    raise
                frame_at=frame.media_time
                if (same_source_as is not None or predicted_only) and engine.last_timestamp is not None:
                    frame_at=engine.last_timestamp
                engine.emit('KEYDOWN',keydown.syn_completed_at,
                    claimed_at=claim_at,requested_at=keydown.requested_at,plan=asdict(plan),
                    frame_at=frame_at,capture_frame_at=frame.media_time,
                    capture_frame_sequence=frame.sequence,
                    prefire_motion=asdict(engine.motion.estimate) if engine.motion.estimate else None,
                    motion_diagnostics=dict(
                        reason=engine.motion.reason,
                        samples=len(engine.motion.points),
                        last_observed_motion_at=engine.motion.last_observed_motion_at,
                        check_age_ms=(None if engine.started_at is None else
                                      (frame_at-engine.started_at)*1000)),
                    great=asdict(engine.planner.target),
                    good=asdict(engine.good) if engine.good else None,
                    dispatch_lag_ms=(keydown.syn_completed_at-plan.intended_press_at)*1000,
                    outside_target_window=(None if plan.timing_mode!='PREDICTED' else
                        bool(keydown.syn_completed_at>plan.latest_press_at)))
            return plan
