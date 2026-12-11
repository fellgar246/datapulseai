"""`datapulse sim`: run and control the ShopFlow simulator from the command line.

    datapulse sim run --scenario late_payments --seed 42 --ticks 48
    datapulse sim tick --count 6
    datapulse sim activate null_customer_fk --start 30 --end 36
    datapulse sim deactivate null_customer_fk
    datapulse sim list

Configuration comes from the environment and `.env` (see `SimulatorSettings`).
Expected errors are printed as `error: <message>` with exit status 1.
"""

from collections.abc import Callable, Sequence
from importlib.metadata import entry_points
from typing import Annotated

import typer

from datapulse_core.errors import DataPulseError
from datapulse_simulator.runner import Simulator, SimulatorSettings, TickReport

__all__ = ["app", "main", "sim"]

app = typer.Typer(
    name="datapulse", help="DataPulse AI command line.", no_args_is_help=True, add_completion=False
)
sim = typer.Typer(help="Run and control the ShopFlow simulator.", no_args_is_help=True)
app.add_typer(sim, name="sim")

for _ep in entry_points(group="datapulse.cli"):
    app.add_typer(_ep.load(), name=_ep.name)


def _simulator(ctx: typer.Context) -> Simulator:
    """The simulator given by the caller (tests pass one as `obj`) or built from settings."""
    if isinstance(ctx.obj, Simulator):
        return ctx.obj
    simulator = Simulator(SimulatorSettings())
    ctx.obj = simulator
    return simulator


def _guarded[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except DataPulseError as exc:
        typer.echo(f"error: {exc.message}", err=True)
        raise typer.Exit(code=1) from None


def _print_ticks(reports: Sequence[TickReport]) -> None:
    for report in reports:
        published = ", ".join(f"{name} {count}" for name, count in report.published.items())
        faults = f"  faults: {', '.join(report.faults)}" if report.faults else ""
        typer.echo(
            f"tick {report.tick:>4}  {report.tick_start:%Y-%m-%d %H:%M}Z  {published}{faults}"
        )
    if reports:
        typer.echo(f"simulated {len(reports)} tick(s); next tick is {reports[-1].tick + 1}")


@sim.command()
def run(
    ctx: typer.Context,
    seed: Annotated[int, typer.Option(help="Seed of the new simulation.")],
    ticks: Annotated[int, typer.Option(min=0, help="Number of ticks to simulate.")],
    scenario: Annotated[
        list[str] | None,
        typer.Option("--scenario", "-s", help="Scenario to activate; repeat for several."),
    ] = None,
) -> None:
    """Start over: reset the sources, activate scenarios and simulate TICKS ticks."""
    simulator = _simulator(ctx)
    reports = _guarded(lambda: simulator.run(seed=seed, ticks=ticks, scenario_ids=scenario or []))
    _print_ticks(reports)


@sim.command()
def tick(
    ctx: typer.Context,
    count: Annotated[int, typer.Option("--count", "-n", min=1, help="Ticks to simulate.")] = 1,
) -> None:
    """Simulate the next ticks of the current simulation."""
    simulator = _simulator(ctx)
    _print_ticks(_guarded(lambda: simulator.tick(count)))


@sim.command()
def activate(
    ctx: typer.Context,
    scenario_id: Annotated[str, typer.Argument(metavar="SCENARIO")],
    start: Annotated[
        int | None, typer.Option(min=0, help="First tick (default: from the file).")
    ] = None,
    end: Annotated[int | None, typer.Option(min=0, help="Last tick, included.")] = None,
) -> None:
    """Activate a scenario."""
    simulator = _simulator(ctx)
    activation = _guarded(lambda: simulator.activate(scenario_id, start_tick=start, end_tick=end))
    until = "until deactivated" if activation.end_tick is None else f"to tick {activation.end_tick}"
    typer.echo(f"activated {scenario_id} from tick {activation.start_tick} {until}")


@sim.command()
def deactivate(
    ctx: typer.Context,
    scenario_id: Annotated[str, typer.Argument(metavar="SCENARIO")],
    at: Annotated[
        int | None, typer.Option(min=0, help="First tick without the fault (default: next tick).")
    ] = None,
) -> None:
    """Stop applying a scenario."""
    simulator = _simulator(ctx)
    _guarded(lambda: simulator.deactivate(scenario_id, at_tick=at))
    typer.echo(f"deactivated {scenario_id}")


@sim.command(name="list")
def list_scenarios(ctx: typer.Context) -> None:
    """List the scenarios and their state at the next tick."""
    simulator = _simulator(ctx)
    status = _guarded(simulator.status)
    if status.clock is None:
        typer.echo("no simulation yet; start one with `datapulse sim run`")
    else:
        typer.echo(f"seed {status.clock.seed}, next tick {status.clock.current_tick}")
    width = max((len(s.scenario.id) for s in status.scenarios), default=8)
    typer.echo(f"{'SCENARIO':<{width}}  {'STATE':<9}  {'TARGET':<16}  {'MUTATION':<15}  WINDOW")
    for item in status.scenarios:
        scenario = item.scenario
        windows = item.activations or ()
        window = ", ".join(_window(a.start_tick, a.end_tick) for a in windows) or (
            "default " + _window(scenario.start_tick, scenario.end_tick)
        )
        typer.echo(
            f"{scenario.id:<{width}}  {item.state:<9}  {scenario.target:<16}  "
            f"{scenario.mutation.type:<15}  {window}"
        )


def _window(start: int, end: int | None) -> str:
    return f"{start}-" if end is None else f"{start}-{end}"


def main() -> None:
    """Entry point of the `datapulse` command."""
    app()
