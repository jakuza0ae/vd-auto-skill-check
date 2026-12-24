"""Input state and timestamps shared by the platform backends."""

from dataclasses import dataclass


@dataclass(frozen=True)
class MouseState:
    held: bool
    healthy: bool
    device: str | None
    error: str | None
    hold_epoch: int | None = None


@dataclass(frozen=True)
class Keydown:
    requested_at: float
    syn_completed_at: float


class InputDisarmed(RuntimeError):
    """The output guard changed after the dispatch gate claimed an attempt."""


class InputPulseBusy(InputDisarmed):
    """The earlier key pulse still owns the output."""


class InputDeadlineMissed(RuntimeError):
    """The final input guard finished after a claimed attempt expired."""
