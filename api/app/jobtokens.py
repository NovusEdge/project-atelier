"""The API's side of the GPU box's tokens (infra/gpu/jobtoken.py, which run-job checks on the box):
a job token for one job of one track, a fetch token for one experiment's out/."""

import importlib.util
import time
from functools import cache
from pathlib import Path

from app.config import get_settings
from app.llm import SHARES_PER_GPU

JOBTOKEN = Path(__file__).resolve().parents[2] / "infra" / "gpu" / "jobtoken.py"
MAX_JOB_TIMEOUT_S = 3600  # run-job's MAX_JOB_TIMEOUT
# A job token is checked once, when atelier gpu connects right after getting it.
JOB_TTL_S = 10 * 60
# A fetch follows the job, which can wait in Slurm's queue and then run for up to an hour.
FETCH_TTL_S = 2 * 3600


@cache
def load():
    spec = importlib.util.spec_from_file_location("ph_jobtoken", JOBTOKEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _secret() -> bytes:
    # Stripped as run-job and setup_bundle strip it: a quoted .env value can carry whitespace.
    return get_settings().job_token_secret.get_secret_value().strip().encode()


def ready() -> bool:
    return bool(_secret())


def job_timeout(remaining_s: float, shares: int) -> int:
    """The longest a job on `shares` may run on the GPU time the run has left: a job on N shares
    counts N/4 of its wall time."""
    return max(0, min(MAX_JOB_TIMEOUT_S, int(remaining_s * SHARES_PER_GPU / shares)))


def job(
    run_id: str, track_id: str, exp: str, job_id: str, shares: int, cap: int, timeout: int
) -> str:
    claims = {
        "use": "job",
        "run": run_id,
        "track": track_id,
        "exp": exp,
        "job": job_id,
        "shares": shares,
        "cap": cap,
        "timeout": timeout,
        "exp_at": int(time.time()) + JOB_TTL_S,
    }
    return load().mint(_secret(), claims)


def fetch(run_id: str, exp: str) -> str:
    claims = {"use": "fetch", "run": run_id, "exp": exp, "exp_at": int(time.time()) + FETCH_TTL_S}
    return load().mint(_secret(), claims)


def data(run_id: str, name: str, use: str) -> str:
    """A token to put a dataset on the box, or to get one back."""
    claims = {"use": use, "run": run_id, "name": name, "exp_at": int(time.time()) + JOB_TTL_S}
    return load().mint(_secret(), claims)
