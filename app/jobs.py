"""Armazenamento de jobs em memoria (com expiracao). Nada fica exposto: cada job
tem uma chave secreta e e removido assim que o cliente sai da pagina."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> float:
    return time.time()


@dataclass
class Job:
    id: str
    url: str
    mode: str = "max"
    key: str = ""
    status: str = "queued"          # queued | running | done | error
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    phase: str = "na fila"
    title: str = ""
    uploader: str = ""
    duration: float = 0.0
    thumbnail: str = ""
    engine: str = ""
    filename: str = ""
    filepath: str = ""
    filesize: int = 0
    quality: str = ""
    error: str = ""
    log: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=_now)
    expires_at: float = field(default_factory=lambda: _now() + 1800)

    def touch(self) -> None:
        self.expires_at = _now() + 1800

    def add_log(self, line: str) -> None:
        self.log.append(line)
        if len(self.log) > 200:
            del self.log[:-200]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("key", None)  # a chave nunca vai para o cliente
        data["created_at_iso"] = datetime.fromtimestamp(self.created_at, tz=timezone.utc).isoformat()
        data["expires_at_iso"] = datetime.fromtimestamp(self.expires_at, tz=timezone.utc).isoformat()
        return data


class JobStore:
    def __init__(self, ttl_seconds: int = 1800) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._ttl = ttl_seconds

    def create(self, url: str, mode: str, key: str = "") -> Job:
        job = Job(id=uuid.uuid4().hex[:12], url=url, mode=mode, key=key)
        job.expires_at = _now() + self._ttl
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            for key, value in fields.items():
                if hasattr(job, key):
                    setattr(job, key, value)

    def remove(self, job_id: str) -> bool:
        """Apaga o job e o arquivo do disco (usado ao sair da pagina)."""
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if job is None:
            return False
        if job.filepath:
            Path(job.filepath).unlink(missing_ok=True)
        return True

    def list(self) -> list[Job]:
        """Uso interno/manutencao. A API nao expoe listagem de jobs."""
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)

    def cleanup(self) -> int:
        now = _now()
        removed = 0
        with self._lock:
            expired = [jid for jid, job in self._jobs.items() if job.expires_at < now]
            for jid in expired:
                job = self._jobs.pop(jid)
                if job.filepath:
                    Path(job.filepath).unlink(missing_ok=True)
                removed += 1
        return removed
