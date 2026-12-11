"""Dashboard eval runner endpoints: /eval/run and /eval/jobs.

Job state (``_EVAL_JOBS``) is owned by the root namespace; this module reads it
through ``_dash`` at call time so tests that clear/patch it stay effective.
"""

from __future__ import annotations

import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi.responses import JSONResponse

from pr_agent.servers import dashboard as _dash

# ---------------------------------------------------------------------------
# Eval runner (P0-8). ``--no-llm`` is used instead of ``--dry-run``: dry-run
# still executes the full real-LLM pipeline (and only skips the GitHub issue),
# which fails/hangs when the model gateway is down. ``--no-llm`` validates the
# corpus diffs through the real parser with zero external calls.
# ---------------------------------------------------------------------------

def _eval_job_view(job: dict) -> dict:
    proc = job.get("proc")
    rc = proc.poll() if proc is not None else job.get("returncode")
    status = "running" if rc is None else "exited"
    return {
        "job_id": job["job_id"],
        "pid": job["pid"],
        "started_at": job["started_at"],
        "status": status,
        "returncode": rc,
        "log": job.get("log"),
    }


def _eval_running_count() -> int:
    running = 0
    for job in _dash._EVAL_JOBS.values():
        proc = job.get("proc")
        if proc is not None and proc.poll() is None:
            running += 1
    return running


@_dash.router.post("/api/dashboard/eval/run")
async def eval_run():
    if _eval_running_count() >= _dash._EVAL_MAX_CONCURRENT:
        return JSONResponse(
            {"error": "too many concurrent eval runs",
             "max_concurrent": _dash._EVAL_MAX_CONCURRENT},
            status_code=429)

    job_id = f"eval-{uuid.uuid4().hex[:12]}"
    runner = _dash._REPO_ROOT / "evals" / "runner.py"
    argv = [sys.executable, str(runner), "--no-llm"]
    log_dir = _dash._REPO_ROOT / "repo_memory" / "eval_jobs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{job_id}.log"
        log_fh = log_path.open("ab")
    except OSError as e:
        return JSONResponse({"error": f"cannot open eval log: {e}"},
                            status_code=500)
    try:
        proc = _dash.subprocess.Popen(
            argv,
            cwd=str(_dash._REPO_ROOT),
            stdin=_dash.subprocess.DEVNULL,
            stdout=log_fh,
            stderr=_dash.subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as e:
        log_fh.close()
        return JSONResponse({"error": f"failed to spawn eval runner: {e}"},
                            status_code=500)
    finally:
        log_fh.close()

    _dash._EVAL_JOBS[job_id] = {
        "job_id": job_id,
        "pid": proc.pid,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "proc": proc,
        "log": str(log_path.relative_to(_dash._REPO_ROOT)),
    }
    # Bound the tracker: drop the oldest exited jobs first.
    while len(_dash._EVAL_JOBS) > _dash._EVAL_MAX_TRACKED:
        exited = [j for j in _dash._EVAL_JOBS.values()
                  if j.get("proc") is not None and j["proc"].poll() is not None]
        if not exited:
            break
        oldest = min(exited, key=lambda j: j["started_at"])
        _dash._EVAL_JOBS.pop(oldest["job_id"], None)

    return JSONResponse({"job_id": job_id, "pid": proc.pid,
                         "status": "running"}, status_code=202)


@_dash.router.get("/api/dashboard/eval/jobs")
async def eval_jobs():
    jobs = [_eval_job_view(j) for j in _dash._EVAL_JOBS.values()]
    jobs.sort(key=lambda j: j["started_at"], reverse=True)
    return JSONResponse({"jobs": jobs, "time": time.time()})
