"""CV freeze evidence and session-local latency estimates.

Media-time phase extrapolation yields an observed response delay, not a
hardware constant or server-confirmed game result. A provisional plateau can
be revoked by later motion; evidence is finalized only when the ring ends.
"""
from dataclasses import dataclass
import math
import statistics

from vd.motion import delta
from vd.vision import same_arc


@dataclass(frozen=True)
class Landing:
    label: str
    angle: float | None
    latency: float | None
    uncertainty: float | None
    eligible: bool
    reason: str
    dispatch_lag: float = 0.0


class FreezeObserver:
    def __init__(self, *, motion, press_at, frame_at, great, good=None, chain=1,
                 late_dispatch=False):
        self.motion=motion
        self.press_at=press_at
        self.great=great
        self.good=good
        self.chain=chain
        self.last_time=frame_at
        self.intervals=[]
        self.plateau=[]
        self.plateau_start=None
        self.plateau_origin=None
        self.offset_low=0.
        self.offset_high=0.
        self.tainted='LATE_DISPATCH' if late_dispatch else None
        self.closed=False
        self.center=None

    def _clear_plateau(self):
        self.plateau=[]
        self.plateau_start=None
        self.plateau_origin=None
        self.offset_low=self.offset_high=0.

    def _has_stable_suffix(self):
        return len(self.plateau)>=2 and self.plateau[-1][0]-self.plateau_start>=.015

    def feed(self, measurement):
        t=measurement.timestamp
        if t==self.last_time:
            return
        if t<self.last_time:
            self.tainted='NONINCREASING_TIME'
            return
        if self.closed:
            return
        # Red scenery after the prompt disappears cannot replace this ring's
        # already observed plateau. Missing white alone can be occlusion.
        if measurement.center is None or measurement.prompt_score<.80:
            self.closed=True
            return
        if self.center is None:
            self.center=measurement.center
        elif math.dist(self.center,measurement.center)>3:
            self.closed=True
            return
        # A different target marks the end of the observed ring, as with a
        # prompt loss. Its timestamp does not open a gap in the old plateau.
        if (t>=self.press_at and measurement.great is not None
                and not same_arc(measurement.great,self.great)):
            self.closed=True
            return
        gap=t-self.last_time
        self.last_time=t
        if gap>.055:
            self.tainted='FRAME_GAP'
            self._clear_plateau()
        if t<self.press_at:
            return
        self.intervals.append(gap)
        self.intervals=self.intervals[-32:]
        if not measurement.candidates:
            if measurement.great is not None and not self._has_stable_suffix():
                self.tainted='NEEDLE_LOST'
                self._clear_plateau()
            return
        if len(measurement.candidates)!=1:
            self.tainted='AMBIGUOUS_NEEDLE'
            occluded_white=(measurement.great is None
                            or measurement.great_source=='TRACKED_NEEDLE_OCCLUSION')
            if (self._has_stable_suffix() and occluded_white
                    and self.good is not None and measurement.good is not None
                    and same_arc(self.good,measurement.good)):
                offsets=[delta(needle.angle,self.plateau_origin) for needle in measurement.candidates]
                matching=sum(max(self.offset_high,offset)-min(self.offset_low,offset)<=1.5
                             for offset in offsets)
                if matching==1:
                    return
            self._clear_plateau()
            return
        angle=measurement.candidates[0].angle
        if self.plateau:
            value=delta(angle,self.plateau_origin)
            low=min(self.offset_low,value)
            high=max(self.offset_high,value)
            if high-low>1.5:
                self._clear_plateau()
            else:
                self.offset_low,self.offset_high=low,high
        if not self.plateau:
            self.plateau_start=t
            self.plateau_origin=angle
        self.plateau.append((t,angle))
        self.plateau=self.plateau[-32:]

    def finish(self, reason):
        if not self._has_stable_suffix():
            return Landing('UNCONFIRMED',None,None,None,False,'NO_STABLE_SUFFIX')
        origin=self.plateau_origin
        offsets=[delta(a,origin) for _,a in self.plateau]
        angle=(origin+statistics.median(offsets))%360
        label=('CV_GREAT' if self.great.contains(angle) else
               'CV_GOOD' if self.good is not None and self.good.contains(angle) else 'CV_MISS')
        rejection=self.tainted
        if reason!='RING_ENDED':rejection='END_'+reason
        if self.chain!=1:rejection='CHAIN_TRANSITION'
        m=self.motion
        if m.samples<6 or m.residual>1.5 or m.speed_scatter>.08*m.speed:
            rejection='UNRELIABLE_PREFIRE_FIT'
        if self.plateau_start-self.press_at>.35:
            rejection='LATE_PLATEAU'
        phase_at_press=m.phase_at(self.press_at)
        angular_delay=delta(angle,phase_at_press%360)
        latency=angular_delay/m.speed
        if not 0<=latency<=.250 or m.speed*.250>=180:
            rejection='AMBIGUOUS_RESPONSE_DELAY'
        period=statistics.median(self.intervals) if self.intervals else .050
        spread=self.offset_high-self.offset_low
        uncertainty=(max(.75,3*m.residual)+spread/2)/m.speed
        uncertainty+=abs(latency)*m.speed_scatter/m.speed+period/2
        return Landing(label,float(angle),float(latency),float(uncertainty),
                       rejection is None,rejection or 'CV_FREEZE_ESTIMATE')


class LeadEstimator:
    """Learn scheduler/output delay only; visual freeze never calibrates lead."""
    SAMPLE_AGE = 120.0

    def __init__(self, lead, uncertainty, *, center_on_typical=False):
        self._initial=(lead,uncertainty)
        self._center_on_typical=center_on_typical
        self.lead=lead
        self.uncertainty=uncertainty
        self.samples=[]
        self.reason='INITIAL_MODEL'

    def observe_dispatch(self, *, at, dispatch_lag, physical, eligible=True):
        if not physical:
            self.reason='NONPHYSICAL'
            return False
        if not eligible:
            self.reason='INELIGIBLE_DISPATCH'
            return False
        if (not all(math.isfinite(v) for v in (at,dispatch_lag))
                or not 0<=dispatch_lag<=.250):
            self.reason='INVALID_DISPATCH'
            return False
        clock_reset=bool(self.samples and at<=self.samples[-1][0])
        if clock_reset:
            self.samples=[]
            self.lead,self.uncertainty=self._initial
        expired=self.expire(at)
        self.samples.append((at,dispatch_lag))
        self.samples=self.samples[-4:]
        if len(self.samples)<2:
            self.reason='COLLECTING'
            return expired or clock_reset
        return self._estimate() or expired

    def expire(self, at):
        if not self.samples or at-self.samples[0][0]<=self.SAMPLE_AGE:
            return False
        self.samples=[s for s in self.samples if at-s[0]<=self.SAMPLE_AGE]
        self.lead,self.uncertainty=self._initial
        if len(self.samples)<2:
            self.reason='DISPATCH_EXPIRED'
        else:
            self._estimate()
        return True

    def _estimate(self):
        values=[s[1] for s in self.samples]
        low=min(values)
        high=max(values)
        if high-low>.025:
            self.reason='INCONSISTENT_DISPATCH'
            return False

        # Vulkan uinput samples show a cheap normal path and isolated stalls.
        # Center the usual press while keeping the observed tail in uncertainty.
        median=statistics.median(values)
        center=median if self._center_on_typical else (low+high)/2
        scatter=1.4826*statistics.median(abs(v-median) for v in values)
        envelope=max(center-low,high-center)
        self.lead=center
        self.uncertainty=max(.003,scatter,envelope)
        self.reason='FRESH_DISPATCH_GROUP'
        return True

    def observe(self, landing, *, at, physical):
        """Compatibility wrapper for old callers and recordings."""
        return self.observe_dispatch(at=at,dispatch_lag=landing.dispatch_lag,
                                     physical=physical,eligible=True)
