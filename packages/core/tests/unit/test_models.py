"""Tests for the shared domain vocabulary."""

from typing import Literal

import pytest

from datapulse_core.models import IncidentStatus, Severity, literal_values


@pytest.mark.unit
def test_literal_values_preserves_declaration_order() -> None:
    assert literal_values(Severity) == ("low", "medium", "high", "critical")
    assert literal_values(IncidentStatus)[0] == "open"


@pytest.mark.unit
@pytest.mark.parametrize("value", [int, Literal[1, 2], str])
def test_literal_values_rejects_non_string_literals(value: object) -> None:
    with pytest.raises(TypeError):
        literal_values(value)
