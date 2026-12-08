"""Background jobs for long-running agent requests.

Why: one agent turn can take 10-60 s (several Gemini calls, possibly falling
back to other models). If the browser waits on one long HTTP request, a
Streamlit re-render or a slow model can make the UI look frozen or lose the
reply. Instead the UI submits a job, gets a job id immediately, and polls
GET /jobs/{id}. The agent keeps running in a worker thread either way, and the
result is also saved in the conversation checkpoint, so nothing is lost.

The jobs call exactly the same functions as the synchronous endpoints, so the
agent's behaviour is identical. Jobs live in memory only: a backend restart
forgets running jobs (the conversation itself is still in checkpoints.db).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from fastapi import HTTPException

log = logging.getLogger("student_agent")


@dataclass
class Job:
    id: str
    kind: str                      # "agent_run" | "schedule_generate" | "schedule_approve"
    thread_id: Optional[str]
    status: str = "running"        # "running" | "done" | "error"
    started: float = field(default_factory=time.time)
    finished: Optional[float] = None
    result: Any = None             # AgentResponse as a dict when done
    error: Optional[str] = None
    error_status: Optional[int] = None

    def to_dict(self) -> dict:
        end = self.finished or time.time()
        return {"job_id": self.id, "kind": self.kind, "thread_id": self.thread_id, "status": self.status,
                "elapsed_seconds": round(end - self.started, 1), "result": self.result,
                "error": self.error, "error_status": self.error_status}


class JobConflictError(RuntimeError):
    def __init__(self, job: Job):
        super().__init__(f"A request is already running for thread '{job.thread_id}' (job {job.id})")
        self.job = job


class JobManager:
    MAX_KEPT = 200  # finished jobs kept for polling; older ones are forgotten

    def __init__(self, max_workers: int = 4):
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="agent-job")
        self._jobs: dict[str, Job] = {}
        self._running_by_thread: dict[str, str] = {}
        self._lock = threading.Lock()

    def submit(self, kind: str, thread_id: Optional[str], fn: Callable[[], Any]) -> Job:
        """Start fn() in the background. Only one running job per conversation thread
        (prevents duplicate submissions from double clicks or re-renders)."""
        with self._lock:
            if thread_id and thread_id in self._running_by_thread:
                raise JobConflictError(self._jobs[self._running_by_thread[thread_id]])
            job = Job(id=uuid.uuid4().hex[:12], kind=kind, thread_id=thread_id)
            self._jobs[job.id] = job
            if thread_id:
                self._running_by_thread[thread_id] = job.id
            self._forget_old()
        self._executor.submit(self._run, job, fn)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def running_for(self, thread_id: str) -> Optional[Job]:
        with self._lock:
            job_id = self._running_by_thread.get(thread_id)
            return self._jobs.get(job_id) if job_id else None

    def _run(self, job: Job, fn: Callable[[], Any]) -> None:
        try:
            result = fn()
            job.result = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
            job.status = "done"
        except HTTPException as exc:  # the endpoint functions raise these for known errors
            job.status, job.error_status, job.error = "error", exc.status_code, str(exc.detail)
        except Exception as exc:  # unexpected: report instead of losing the job
            log.exception("Background job %s failed", job.id)
            job.status, job.error_status = "error", 500
            job.error = f"{type(exc).__name__}: {str(exc)[:300]}"
        finally:
            job.finished = time.time()
            with self._lock:
                if job.thread_id and self._running_by_thread.get(job.thread_id) == job.id:
                    del self._running_by_thread[job.thread_id]

    def _forget_old(self) -> None:
        excess = len(self._jobs) - self.MAX_KEPT
        if excess <= 0:
            return
        finished = sorted((j for j in self._jobs.values() if j.status != "running"), key=lambda j: j.started)
        for j in finished[:excess]:
            del self._jobs[j.id]
