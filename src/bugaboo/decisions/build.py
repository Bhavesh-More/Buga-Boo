"""Build the provider the worker uses from ``Settings``."""

from __future__ import annotations

from bugaboo.config import DeciderSwitch, Settings
from bugaboo.decisions.local import LocalDecider
from bugaboo.decisions.provider import DecisionProvider
from bugaboo.decisions.rules import RulesOnlyProvider


def build_provider(settings: Settings) -> DecisionProvider:
    if settings.decider is DeciderSwitch.ON:
        return LocalDecider(settings)
    return RulesOnlyProvider()
