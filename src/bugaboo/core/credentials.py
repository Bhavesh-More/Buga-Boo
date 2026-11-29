"""The forge credential's state (features 0 and 8): never ``REVOKED`` without Gitea's word."""

from __future__ import annotations

from enum import StrEnum


class CredentialStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKING = "REVOKING"
    REVOKED = "REVOKED"  # Gitea confirmed the token is gone
    REVOKE_FAILED = "REVOKE_FAILED"  # dropped locally, but Gitea did not confirm: say so, in red
