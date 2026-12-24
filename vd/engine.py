"""Single-owner check lifecycle used by live dry-run and recorded replay.

Only observations create generations. Timeouts can end a generation, never
create one. There is no physical input here; callers must dispatch a claimed
plan under the same lock as all engine mutations.
"""
from collections import deque
from dataclasses import asdict
import math
from statistics import median

from vd.motion import MotionTracker, delta
from vd.planning import Planner, DEFAULT_RESPONSE_DELAY_SECONDS
from vd.vision import same_arc


CHAIN_FAST_SHIFT_DEGREES=25
VULKAN_SEED_MIN_SPEED=1200.0
VULKAN_IMMINENT_MIN_SPEED=950.0
VULKAN_IMMINENT_MIN_SPAN=.025


class Engine:
    def __init__(self, *, lead_seconds=DEFAULT_RESPONSE_DELAY_SECONDS, lead_uncertainty=.020,
                 absence_seconds=.12, seed_confirmed_motion=False, seed_motion_min_speed=0,
                 seed_motion_when_imminent=False, recover_single_arc_gap=False):
        self.planner=Planner(lead_seconds=lead_seconds,lead_uncertainty=lead_uncertainty)
        self.motion=MotionTracker()
        self.absence_seconds=absence_seconds
        self.seed_confirmed_motion=seed_confirmed_motion
        self.seed_motion_min_speed=seed_motion_min_speed
        self.seed_motion_when_imminent=seed_motion_when_imminent
        self.recover_single_arc_gap=recover_single_arc_gap
        self._arc_gap=None
        self.active=False
        self.center=None
        self.target=None
        self.good=None
        self.pending=None
        self.pending_at=None
        self.last_visible=None
        self.visibility_loss=None
        self.last_timestamp=None
        self.capture_intervals=deque(maxlen=8)
        self.started_at=None
        self.attempt_at=None
        self.last_reliable_motion_at=None
        self.input_hold_epoch=None
        self.publication_blocked_version=None
        self.chain=0
        self.reason='WAITING_FOR_RING'
        self.events=[]

    @property
    def generation(self):
        return self.planner.generation

    def emit(self, kind, at, **values):
        self.events.append(dict(kind=kind,at=at,generation=self.generation,
                                chain=self.chain,**values))

    def take_events(self):
        events,self.events=self.events,[]
        for event in events:
            if event['kind']=='PRESS_CLAIM':
                event['plan']=asdict(event['plan'])
        return events

    def capture_max_age(self):
        """Age limit from recent frame timestamps, independent of needle tracking."""
        period=self.motion.DEFAULT_CAPTURE_PERIOD
        if len(self.capture_intervals)>=3:
            period=max(period,median(self.capture_intervals))
        return min(self.planner.max_age,self.motion.max_gap,2*period)

    def _seed_speed_allowed(self, first, current, timestamp, now):
        if not self.seed_motion_min_speed:
            return True
        span=timestamp-self.pending_at
        travel=delta(current.angle,first.angle)
        if travel>self.motion.MAX_SPEED*span+self.motion.EARLY_ANGLE_TOLERANCE:
            return False
        speed=travel/span
        if speed>=self.seed_motion_min_speed:
            return True
        if (not self.seed_motion_when_imminent or span<VULKAN_IMMINENT_MIN_SPAN
                or speed<VULKAN_IMMINENT_MIN_SPEED):
            return False
        distance=self.planner.target_phase-(first.angle+travel)
        press_at=timestamp+distance/speed-self.planner.lead
        # Waiting one more interval could miss the center. Keep the short fit
        # only if its timer will still have fresh pixels when it can fire.
        return now<=press_at<=min(now+span,timestamp+self.capture_max_age())

    def _unique_moving_pair(self, previous, current, timestamp):
        max_travel=min(179,self.motion.MAX_SPEED*(timestamp-self.pending_at)
                       +self.motion.EARLY_ANGLE_TOLERANCE)
        stationary=set()
        moving=[]
        for first in previous:
            for last in current:
                travel=delta(last.angle,first.angle)
                if abs(travel)<=2:
                    stationary.update((first,last))
                elif 4<=travel<=max_travel:
                    moving.append((first,last))
        unmatched=[(first,last) for first,last in moving
                   if first not in stationary and last not in stationary]
        return unmatched[0] if len(unmatched)==1 else None

    def _matching_gap_phase(self, m):
        fit=self.motion.estimate
        if (fit is None or len(m.candidates)!=1 or self.center is None or m.center is None
                or math.dist(self.center,m.center)>3
                or not 0<m.timestamp-fit.at<=self.capture_max_age()+1e-9):
            return None
        angle=m.candidates[0].angle
        projected=fit.phase_at(m.timestamp)
        error=delta(angle,projected)
        if delta(angle,fit.phase)<1 or abs(error)>3:
            return None
        return projected+error

    def _can_resume_after_arc_gap(self, m, now, gap):
        phase=self._matching_gap_phase(m)
        if phase is None or not same_arc(self.target,m.great):
            return False
        gap_at,gap_phase=gap
        max_travel=self.motion.MAX_SPEED*(m.timestamp-gap_at)+self.motion.EARLY_ANGLE_TOLERANCE
        if not .5<=phase-gap_phase<=max_travel:
            return False
        remaining=self.planner.target_phase-phase
        press_at=m.timestamp+remaining/self.motion.estimate.speed-self.planner.lead
        return now<=press_at<=m.timestamp+self.capture_max_age()

    def bind_input_hold(self, epoch):
        if self.input_hold_epoch is not None and self.input_hold_epoch!=epoch:
            self.invalidate_tracking('LMB_HOLD_CHANGED')
        self.input_hold_epoch=epoch

    def invalidate_tracking(self, reason, *, arc_gap=None):
        """Disarm input and retain motion only for explicit revalidation."""
        if arc_gap is None:
            self.motion.reset_fit()
        self._arc_gap=arc_gap
        self.planner.invalidate(reason)
        self.attempt_at=None
        self.pending=None
        self.pending_at=None
        if reason=='LMB_HOLD_CHANGED':
            self.visibility_loss=None
        self.reason=reason

    def cancel(self, reason, now):
        if self.active and not self.planner.fired and reason=='RING_ENDED':
            self.emit('MISSED_END_DIAGNOSTIC',now,
                      end_reason=reason,
                      planner_reason_before_end=self.planner.reason,
                      motion_reason_before_end=self.motion.reason,
                      plan_before_end=(asdict(self.planner.current)
                                       if self.planner.current else None),
                      motion_before_end=(asdict(self.motion.estimate)
                                         if self.motion.estimate else None),
                      occurrence_before_end=(asdict(self.planner.occurrence)
                                             if self.planner.occurrence else None),
                      started_at=self.started_at,
                      last_reliable_motion_at=self.last_reliable_motion_at,
                      last_visible=self.last_visible,
                      visibility_loss=self.visibility_loss)
        self.planner.invalidate(reason)
        self.reason=reason
        if self.active:
            self.emit('END',now,reason=reason,pressed=self.planner.fired)
        self.active=False
        self.center=None
        self.target=None
        self.good=None
        self.pending=None
        self.pending_at=None
        self.last_visible=None
        self.visibility_loss=None
        self.last_reliable_motion_at=None
        self.motion.reset()
        self._arc_gap=None
        self.attempt_at=None
        self.chain=0
        if reason=='SOURCE_RECREATED':
            self.last_timestamp=None
            self.capture_intervals.clear()

    def observe(self, m, *, now, held=True):
        if not math.isfinite(now):
            raise ValueError('Non-finite decision time')
        if not held:
            self.cancel('LMB_RELEASED',now)
            return
        if not math.isfinite(m.timestamp) or not -.002<=now-m.timestamp<=self.planner.max_age:
            self.invalidate_tracking('STALE_FRAME')
            return
        if self.last_timestamp is not None:
            interval=m.timestamp-self.last_timestamp
            if interval<=0:
                self.invalidate_tracking('NONINCREASING_TIME')
                return
            if interval>self.motion.max_gap:
                self.capture_intervals.clear()
                self.invalidate_tracking('FRAME_GAP')
            else:
                self.capture_intervals.append(interval)
        self.last_timestamp=m.timestamp
        visible=m.prompt_score>=.80 and m.center is not None and m.great is not None
        if not visible:
            if self.active and not self.planner.fired and self.visibility_loss is None:
                self.visibility_loss=dict(frame_at=m.timestamp,observed_at=now,
                                          measurement_reason=m.reason,tracking=self.snapshot())
            plan=self.planner.current
            arc_gap=None
            if (self.recover_single_arc_gap and self.active and not self.planner.fired
                    and plan is not None and plan.timing_mode=='PREDICTED'
                    and self.motion.reason=='MEASURED' and m.reason=='NO_TARGET' and m.prompt_score>=.80):
                phase=self._matching_gap_phase(m)
                if phase is not None:
                    arc_gap=(m.timestamp,phase)
            self.invalidate_tracking('RING_NOT_VISIBLE',arc_gap=arc_gap)
            if self.last_visible is not None and m.timestamp-self.last_visible>=self.absence_seconds:
                self.cancel('RING_ENDED',now)
            return
        self.last_visible=m.timestamp
        self.visibility_loss=None
        if self._arc_gap is not None:
            if not self._can_resume_after_arc_gap(m,now,self._arc_gap):
                self.motion.reset_fit()
            self._arc_gap=None
        shifted=(not self.active or not same_arc(self.target,m.great)
                 or math.dist(self.center,m.center)>3)
        motion_candidates=m.candidates
        if shifted:
            self.reason='CONFIRMING_GEOMETRY'
            previous_target=self.target
            previous_occurrence=self.planner.occurrence
            if self.planner.current is not None:
                self.planner.invalidate('GEOMETRY_PENDING')
            self.attempt_at=None
            continuing_chain=(self.active and self.planner.fired
                              and math.dist(self.center,m.center)<=3)
            large_chain_shift=(continuing_chain and previous_target is not None and
                               abs(delta(m.great.start,previous_target.start))
                               >=CHAIN_FAST_SHIFT_DEGREES)
            if not continuing_chain:
                self.motion.reset_fit()
            pending_matches=(self.pending is not None
                and same_arc(self.pending[0],m.great)
                and math.dist(self.pending[1],m.center)<=3)
            if not large_chain_shift:
                if (not pending_matches or self.pending_at is None
                        or m.timestamp-self.pending_at>self.motion.max_gap):
                    self.pending=(m.great,m.center,m.candidates)
                    self.pending_at=m.timestamp
                    return
                if m.timestamp-self.pending_at<.012:
                    return
            strongest=max(m.candidates,key=lambda c:c.contrast,default=None)
            prior_fired=self.active and self.planner.fired
            if self.active:
                self.emit('END',now,reason='GEOMETRY_CHANGED',pressed=self.planner.fired)
            self.chain=self.chain+1 if prior_fired else 1
            self.target=m.great
            self.good=m.good
            self.center=m.center
            previous_candidates=self.pending[2] if pending_matches else ()
            first=max(previous_candidates,key=lambda c:c.contrast,default=None)
            if (not continuing_chain and previous_candidates and m.candidates
                    and (len(previous_candidates)>1 or len(m.candidates)>1)):
                pair=self._unique_moving_pair(previous_candidates,m.candidates,m.timestamp)
                if pair is not None:
                    first,strongest=pair
                    motion_candidates=(strongest,)
            initial=(first.angle if first is not None else
                     strongest.angle if strongest is not None else m.great.center)
            occurrence_start=None
            if continuing_chain:
                phase_floor=(self.motion.last_unwrapped
                             if self.motion.last_unwrapped is not None
                             else self.motion.unwrap_floor)
                if phase_floor is not None:
                    initial=phase_floor+delta(initial,phase_floor)
                if previous_target is not None and previous_occurrence is not None:
                    forward_shift=(m.great.start-previous_target.start)%360
                    occurrence_start=previous_occurrence.great_start+forward_shift
            self.planner.begin(m.great,initial,m.good,
                               occurrence_start=occurrence_start)
            if not continuing_chain:
                self.motion.reset()
                can_seed=(self.seed_confirmed_motion and len(previous_candidates)==1
                          and len(m.candidates)==1 and now-self.pending_at<=self.planner.max_age
                          and self._seed_speed_allowed(first,strongest,m.timestamp,now))
                if can_seed:
                    self.motion.update(self.pending_at,(first,))
                else:
                    self.motion.unwrap_floor=initial
                self.last_reliable_motion_at=None
            self.active=True
            self.started_at=m.timestamp
            self.attempt_at=now+.300
            self.pending=None
            self.pending_at=None
            self.emit('BEGIN',now,target=asdict(m.great))
        else:
            self.pending=None
            self.pending_at=None
        self.motion.white_width=self.target.width
        estimate=self.motion.update(m.timestamp,motion_candidates)
        if estimate is not None:
            self.last_reliable_motion_at=estimate.last_motion_at
        if self.planner.fired:
            self.reason='OBSERVING_AFTER_PRESS'
            return
        if (estimate is None and self.last_reliable_motion_at is None and len(m.candidates)==1
                and self.motion.reason in ('STALLED','WAITING_FOR_MOVEMENT')
                and m.timestamp-self.started_at>=self.motion.capture_stall_after()):
            # A needle stationary from acquisition can be the stop left by
            # a previous press. Keep the fallback for a moving check that stalls.
            self.attempt_at=None
        plan=self.planner.update(estimate,frame_at=m.timestamp,now=now)
        self.reason=self.planner.reason if estimate is not None else self.motion.reason
        if plan:
            self.attempt_at=plan.press_at
            self.reason=plan.timing_mode
        elif self.attempt_at is not None and now>=self.attempt_at:
            self.planner.attempt_now(frame_at=m.timestamp,now=now,reason=self.motion.reason)
            self.reason='LAST_CHANCE'

    def poll(self, now, *, held=True, capture_alive=True):
        if not held or not capture_alive:
            self.cancel('LMB_RELEASED' if not held else 'CAPTURE_LOST',now)
            return None
        plan=self.planner.current
        if (plan is None and self.active and not self.planner.fired
                and self.attempt_at is not None and now>=self.attempt_at
                and self.last_timestamp is not None):
            plan=self.planner.attempt_now(frame_at=self.last_timestamp,now=now,
                reason='TRACKING_UNAVAILABLE')
        if plan is not None and now>plan.latest_press_at and now<=plan.valid_until:
            frame_at=self.last_timestamp if self.last_timestamp is not None else plan.valid_until-self.planner.max_age
            plan=self.planner.update(self.motion.estimate,frame_at=frame_at,now=now)
            if plan is None:
                plan=self.planner.attempt_now(frame_at=frame_at,now=now,reason='DEADLINE_MISSED')
            if plan is not None:
                self.attempt_at=plan.press_at
        if plan is not None and now>plan.valid_until:
            self.invalidate_tracking('OBSERVATION_EXPIRED')
            return None
        if plan is None:
            return None
        if not self.planner.claim(plan,now=now,held=held,capture_alive=capture_alive):
            if self.planner.current is None:
                self.reason=self.planner.reason
            return None
        # The immutable plan can be serialized when the runtime drains events.
        self.emit('PRESS_CLAIM',now,plan=plan)
        self.reason='OBSERVING_AFTER_PRESS'
        return plan

    def snapshot(self):
        return dict(generation=self.generation,chain=self.chain,active=self.active,
                    fallback_press_at=self.attempt_at,
                    lead_seconds=self.planner.lead,lead_uncertainty=self.planner.lead_uncertainty,
                    reason=self.reason,motion_reason=self.motion.reason,
                    motion=asdict(self.motion.estimate) if self.motion.estimate else None,
                    plan=asdict(self.planner.current) if self.planner.current else None)
