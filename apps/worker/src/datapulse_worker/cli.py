"""`datapulse incident`: inspect and investigate incidents from the command line.

datapulse incident investigate <incident-uuid>
datapulse incident investigate <incident-uuid> --enqueue
datapulse incident investigate <incident-uuid> --json
"""

import asyncio
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

import typer

from datapulse_core.errors import DataPulseError
from datapulse_core.queue.arq import ArqTaskQueue
from datapulse_core.settings import Settings, load_settings
from datapulse_worker.tasks import InvestigationReport, enqueue_investigation, run_investigation

__all__ = ["incident"]

incident = typer.Typer(help="Inspect and investigate data quality incidents.", no_args_is_help=True)


def _settings(ctx: typer.Context) -> Settings:
    if isinstance(ctx.obj, Settings):
        return ctx.obj
    settings = load_settings()
    ctx.obj = settings
    return settings


def _guarded[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except DataPulseError as exc:
        typer.echo(f"error: {exc.message}", err=True)
        raise typer.Exit(code=1) from None


def _print_report(report: InvestigationReport) -> None:
    typer.echo(f"incident: {report.incident_id}")
    if report.triage is not None:
        triage = report.triage
        typer.echo(
            f"triage: {triage.decision} (severity={triage.severity}) - {triage.justification}"
        )
    if report.rca is None:
        return
    rca = report.rca
    typer.echo(f"rca: {rca.outcome} (run={rca.run_id})")
    if rca.hypothesis is not None:
        hyp = rca.hypothesis
        typer.echo(
            f"root_node: {hyp.root_node}  category: {hyp.category}  "
            f"confidence: {hyp.confidence:.2f}"
        )
        typer.echo(f"explanation: {hyp.explanation}")
        typer.echo("evidence:")
        for item in hyp.evidence:
            status = "valid" if item.valid else "invalid"
            typer.echo(f"  - [{item.kind} | {status}] {item.summary}")
    if rca.escalation_reason:
        typer.echo(f"escalation_reason: {rca.escalation_reason}")


@incident.command()
def investigate(
    ctx: typer.Context,
    incident_id: Annotated[UUID, typer.Argument(metavar="INCIDENT_ID")],
    enqueue: Annotated[
        bool,
        typer.Option("--enqueue", help="Enqueue on the background worker instead of running here."),
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Print the investigation output as JSON."),
    ] = False,
) -> None:
    """Run triage and root cause analysis for an incident."""
    settings = _settings(ctx)
    if enqueue:
        queue = ArqTaskQueue(str(settings.redis_url))
        task_name, task_id = _guarded(
            lambda: asyncio.run(enqueue_investigation(settings, queue, incident_id, actor="cli"))
        )
        if as_json:
            typer.echo(
                f'{{"incident_id":"{incident_id}","task_name":"{task_name}","task_id":"{task_id}"}}'
            )
        else:
            typer.echo(f"queued {task_name} for {incident_id} (task {task_id})")
        return

    report = _guarded(lambda: run_investigation(settings, incident_id))
    if as_json:
        typer.echo(report.model_dump_json(indent=2))
    else:
        _print_report(report)
