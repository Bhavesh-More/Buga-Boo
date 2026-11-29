"""``python -m bugaboo.decider``: serve on the internal network only."""

from __future__ import annotations

import uvicorn

from bugaboo.decider.app import PORT
from bugaboo.log import configure_logging


def main() -> None:
    configure_logging("INFO", json=True)
    uvicorn.run(
        "bugaboo.decider.app:app",
        host="0.0.0.0",  # noqa: S104 - the decider's only network is internal
        port=PORT,
        workers=1,
        log_config=None,
        limit_concurrency=8,
    )


if __name__ == "__main__":
    main()
