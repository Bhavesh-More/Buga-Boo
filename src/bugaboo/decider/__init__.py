"""The decider service (feature 1): no secrets, no network, only outputs probabilities.

It answers typed questions about typed facts with NLI probabilities and scores PR text for
prompt injection. It can never authorize anything (SAFETY.md, DECIDER_CAUTION_ONLY).
"""
