"""Worker side of the local decision layer (feature 1).

Rule D-001 (``RuleId.DECIDER_CAUTION_ONLY`` in SAFETY.md): the decider may only add
caution. Nothing in this package can authorize a write, skip a check or lower a risk; the
gateway never imports it.
"""
