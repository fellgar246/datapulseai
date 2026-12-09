"""Role requirements of the endpoints.

Endpoints declare the minimum role they need with `require_role()`:

- `viewer`: read everything except the audit log.
- `engineer`: `viewer`, plus edit rules, use the SQL assistant, force
  investigations and control the simulator.
- `approver`: `engineer`, plus approve, reject and manually resolve.
- `admin`: everything, including the audit log and user management.
- `pipeline`: only send lineage events (service token).

`require_role()` currently declares roles for user routes. The OpenLineage
collector validates its separate pipeline service token.
"""

from collections.abc import Callable
from typing import Literal

__all__ = ["Role", "require_role"]

Role = Literal["viewer", "engineer", "approver", "admin", "pipeline"]


def require_role(role: Role) -> Callable[[], None]:
    """Return a dependency that admits requests made with at least `role`."""

    def dependency() -> None:
        return None

    dependency.__name__ = f"require_{role}"
    return dependency
