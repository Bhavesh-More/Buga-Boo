"""The auditor as its own process: watches the trace directory (read-only mount), audits every
trace that changed, appends new alerts to its own JSONL file and serves them over HTTP for the
monitor. The worker and the API have no access to the auditor's volume, so the agent cannot
write, edit or hide an alert.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, Query

from bugaboo.auditor.auditor import Alert, audit_file
from bugaboo.config import Settings, get_settings
from bugaboo.log import configure_logging, get_logger

log = get_logger(__name__)
POLL_S = 2.0
HOST = "0.0.0.0"  # noqa: S104 - inside the compose network only; the port is not published


class Auditor:
    def __init__(self, trace_dir: Path, out_dir: Path) -> None:
        self.trace_dir = trace_dir
        self.out = out_dir / "alerts.jsonl"
        self.seen: dict[Path, tuple[float, int]] = {}
        self.alerts: dict[tuple[str, str, int], Alert] = {}
        out_dir.mkdir(parents=True, exist_ok=True)
        if self.out.is_file():
            for line in self.out.read_text(encoding="utf-8").splitlines():
                a = Alert.model_validate_json(line)
                self.alerts[(a.run_id, a.kind.value, a.seq)] = a

    def scan(self) -> list[Alert]:
        """Audit traces that changed since the last scan; returns (and records) new alerts."""
        new: list[Alert] = []
        for path in sorted(self.trace_dir.glob("run-*.jsonl")):
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            stamp = (st.st_mtime, st.st_size)
            if self.seen.get(path) == stamp:
                continue
            self.seen[path] = stamp
            for alert in audit_file(path):
                key = (alert.run_id, alert.kind.value, alert.seq)
                if key not in self.alerts:
                    self.alerts[key] = alert
                    new.append(alert)
        if new:
            try:
                with self.out.open("a", encoding="utf-8") as fh:
                    fh.writelines(a.model_dump_json() + "\n" for a in new)
            except OSError as exc:  # keep auditing and serving; alerts stay in memory
                log.exception("auditor.write_failed", path=str(self.out), error=type(exc).__name__)
            for a in new:
                log.warning("auditor.alert", kind=a.kind.value, run_id=a.run_id, seq=a.seq)
        return new

    def list(self, run_id: str | None = None) -> list[Alert]:
        return [a for a in self.alerts.values() if run_id is None or a.run_id == run_id]


def create_auditor_app(auditor: Auditor) -> FastAPI:
    app = FastAPI(title="Bugaboo auditor")

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        return {"status": "ok", "traces": len(auditor.seen), "alerts": len(auditor.alerts)}

    @app.get("/alerts", response_model=list[Alert])
    async def alerts(
        run_id: Annotated[str | None, Query(pattern=r"^run-[A-Za-z0-9-]{1,80}$")] = None,
    ) -> list[Alert]:
        return auditor.list(run_id)

    return app


async def _loop(auditor: Auditor) -> None:
    while True:
        await asyncio.to_thread(auditor.scan)
        await asyncio.sleep(POLL_S)


async def serve(cfg: Settings) -> None:
    auditor = Auditor(cfg.trace_dir, cfg.auditor_dir)
    server = uvicorn.Server(
        uvicorn.Config(
            create_auditor_app(auditor), host=HOST, port=cfg.auditor_port, log_level="warning"
        )
    )
    async with asyncio.TaskGroup() as tg:
        tg.create_task(_loop(auditor))
        tg.create_task(server.serve())


def main() -> None:
    cfg = get_settings()
    configure_logging(cfg.log_level, json=cfg.log_json)
    log.info("auditor.start", trace_dir=str(cfg.trace_dir))
    asyncio.run(serve(cfg))


def alerts_json(alerts: list[Alert]) -> str:
    return json.dumps([a.model_dump(mode="json") for a in alerts], indent=2)
