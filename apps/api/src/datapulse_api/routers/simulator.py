"""Control the ShopFlow simulator: scenario catalog, activations and ticks.

The catalog never includes a scenario's ground truth or pass criteria: those are
for the evaluator only, and the console must not leak them to investigators.
"""

from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Body, Depends, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from datapulse_api.auth import require_role
from datapulse_simulator.faults import Activation
from datapulse_simulator.runner import ScenarioState, ScenarioStatus, Simulator, TickReport

__all__ = ["MAX_TICKS", "router"]

MAX_TICKS = 168
"""Most ticks one request may simulate (one simulated week)."""

router = APIRouter(prefix="/simulator", tags=["simulator"])


def get_simulator(request: Request) -> Simulator:
    """The simulator the application was created with."""
    return cast(Simulator, request.app.state.simulator)


SimulatorDep = Annotated[Simulator, Depends(get_simulator)]


class Window(BaseModel):
    start_tick: int
    end_tick: int | None
    """Last tick, included; `null` while the scenario stays active until deactivated."""


class ScenarioOut(BaseModel):
    id: str
    title: str
    target: str
    mutation: str
    default_window: Window
    state: ScenarioState
    """State at the next tick: `inactive`, `scheduled`, `active` or `ended`."""
    activations: list[Window]


class ClockOut(BaseModel):
    seed: int
    start: datetime
    next_tick: int


class CatalogOut(BaseModel):
    clock: ClockOut | None
    """`null` until the first simulation starts."""
    scenarios: list[ScenarioOut]


class ActivateIn(BaseModel):
    start_tick: int | None = Field(default=None, ge=0)
    end_tick: int | None = Field(default=None, ge=0)


class DeactivateIn(BaseModel):
    at_tick: int | None = Field(default=None, ge=0, description="Default: the next tick.")


class TickIn(BaseModel):
    ticks: int = Field(default=1, ge=1, le=MAX_TICKS)


class TickOut(BaseModel):
    tick: int
    tick_start: datetime
    published: dict[str, int]
    faults: list[str]


class TicksOut(BaseModel):
    ticks: list[TickOut]


def _window(start: int, end: int | None) -> Window:
    return Window(start_tick=start, end_tick=end)


def _scenario_out(status: ScenarioStatus) -> ScenarioOut:
    scenario = status.scenario
    return ScenarioOut(
        id=scenario.id,
        title=scenario.title,
        target=scenario.target,
        mutation=scenario.mutation.type,
        default_window=_window(scenario.start_tick, scenario.end_tick),
        state=status.state,
        activations=[_window(a.start_tick, a.end_tick) for a in status.activations],
    )


def _catalog(simulator: Simulator) -> CatalogOut:
    status = simulator.status()
    clock = status.clock
    return CatalogOut(
        clock=ClockOut(seed=clock.seed, start=clock.start, next_tick=clock.current_tick)
        if clock
        else None,
        scenarios=[_scenario_out(s) for s in status.scenarios],
    )


def _tick_out(report: TickReport) -> TickOut:
    return TickOut(
        tick=report.tick,
        tick_start=report.tick_start,
        published=dict(report.published),
        faults=list(report.faults),
    )


@router.get(
    "/scenarios",
    summary="Scenario catalog and state",
    dependencies=[Depends(require_role("viewer"))],
)
def list_scenarios(simulator: SimulatorDep) -> CatalogOut:
    """The clock and every scenario with its state at the next tick."""
    return _catalog(simulator)


@router.post(
    "/scenarios/{scenario_id}/activate",
    summary="Activate a scenario",
    dependencies=[Depends(require_role("engineer"))],
)
def activate(
    scenario_id: str,
    simulator: SimulatorDep,
    body: Annotated[ActivateIn | None, Body()] = None,
) -> ScenarioOut:
    """Activate the scenario; without a body, the window is the one in its file."""
    body = body or ActivateIn()
    activation: Activation = simulator.activate(
        scenario_id, start_tick=body.start_tick, end_tick=body.end_tick
    )
    return _scenario_out(_find(simulator, activation.scenario.id))


@router.post(
    "/scenarios/{scenario_id}/deactivate",
    summary="Deactivate a scenario",
    dependencies=[Depends(require_role("engineer"))],
)
def deactivate(
    scenario_id: str,
    simulator: SimulatorDep,
    body: Annotated[DeactivateIn | None, Body()] = None,
) -> ScenarioOut:
    """Stop applying the scenario from `at_tick`, by default the next tick."""
    body = body or DeactivateIn()
    simulator.deactivate(scenario_id, at_tick=body.at_tick)
    return _scenario_out(_find(simulator, scenario_id))


@router.post(
    "/tick",
    summary="Advance the simulation",
    dependencies=[Depends(require_role("engineer"))],
)
async def advance(
    simulator: SimulatorDep, body: Annotated[TickIn | None, Body()] = None
) -> TicksOut:
    """Simulate the next `ticks` ticks (1 by default, at most one week)."""
    count = (body or TickIn()).ticks
    reports = await run_in_threadpool(simulator.tick, count)
    return TicksOut(ticks=[_tick_out(r) for r in reports])


def _find(simulator: Simulator, scenario_id: str) -> ScenarioStatus:
    return next(s for s in simulator.status().scenarios if s.scenario.id == scenario_id)
