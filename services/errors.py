"""Exceptions shared by the service layer."""
from __future__ import annotations


class ValidationError(ValueError):
    """Bad input from a user (shown next to the form field)."""


class WorkflowError(Exception):
    """An action is not allowed in the current state (wrong order, already confirmed, gate closed)."""


class ChecksFailed(WorkflowError):
    """Layer 1 blocked the action. `results` holds every rule with its findings."""

    def __init__(self, results):
        self.results = results
        bad = [f.message for r in results for f in r.findings]
        super().__init__("; ".join(bad[:3]) + (f" (+{len(bad) - 3} more)" if len(bad) > 3 else ""))
