"""Tests for the domain error hierarchy."""

import re

import pytest

from datapulse_core import errors
from datapulse_core.errors import DataPulseError, NotFoundError


def _all_error_classes() -> list[type[DataPulseError]]:
    found: list[type[DataPulseError]] = []
    pending: list[type[DataPulseError]] = [DataPulseError]
    while pending:
        cls = pending.pop()
        found.append(cls)
        pending.extend(cls.__subclasses__())
    return [cls for cls in found if cls.__module__ == errors.__name__]


@pytest.mark.unit
def test_error_codes_are_unique_snake_case() -> None:
    codes = [cls.code for cls in _all_error_classes()]

    assert len(codes) == len(set(codes))
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", code) for code in codes)


@pytest.mark.unit
def test_error_carries_message_code_status_and_context() -> None:
    error = NotFoundError("Incident not found", context={"incident_id": "inc-1"})

    assert str(error) == "Incident not found"
    assert error.message == "Incident not found"
    assert error.code == "not_found"
    assert error.status == 404
    assert error.context == {"incident_id": "inc-1"}
    assert isinstance(error, DataPulseError)


@pytest.mark.unit
def test_context_defaults_to_empty_and_is_copied() -> None:
    source = {"key": "value"}
    error = DataPulseError("boom", context=source)
    source["key"] = "changed"

    assert DataPulseError("boom").context == {}
    assert error.context == {"key": "value"}


@pytest.mark.unit
def test_subclasses_can_define_new_codes() -> None:
    class BudgetExceededError(DataPulseError):
        code = "budget_exceeded"
        status = 429

    error = BudgetExceededError("Investigation budget exhausted")

    assert error.code == "budget_exceeded"
    assert error.status == 429


@pytest.mark.unit
def test_repr_shows_code_and_message() -> None:
    assert repr(NotFoundError("missing")) == "NotFoundError(code='not_found', message='missing')"
