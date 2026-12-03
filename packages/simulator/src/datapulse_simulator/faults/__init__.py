"""Fault injection: scenario files, the engine that applies them, and the fault log."""

from datapulse_simulator.faults.engine import (
    Activation,
    FaultEngine,
    Mutation,
    MutationContext,
    MutationOutcome,
    Row,
    TickBatch,
)
from datapulse_simulator.faults.log import DuckDBFaultLog, FaultLog, FaultRecord, InMemoryFaultLog
from datapulse_simulator.faults.mutations import DEFAULT_MUTATIONS
from datapulse_simulator.faults.schema import Scenario, load_scenario, load_scenarios

__all__ = [
    "DEFAULT_MUTATIONS",
    "Activation",
    "DuckDBFaultLog",
    "FaultEngine",
    "FaultLog",
    "FaultRecord",
    "InMemoryFaultLog",
    "Mutation",
    "MutationContext",
    "MutationOutcome",
    "Row",
    "Scenario",
    "TickBatch",
    "load_scenario",
    "load_scenarios",
]
