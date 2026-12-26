"""Write one MLflow trace to the Databricks workspace, as the managed identity.

For the probe only. MLflow's own client is used here so the proof exercises the same
path the real service will. It reads the workspace address and token from the
process environment, so the token is put there for the length of this process:
acceptable in a probe, not the way the real service should hand it over.

The trace holds numbers and fixed words only, never any text from a caller.
"""

from __future__ import annotations

import os
import time
from typing import Any


def write_trace(host: str, token: str, experiment_id: str, origin: str) -> dict[str, Any]:
    """Blocking. Run it in a thread."""
    os.environ["DATABRICKS_HOST"] = host
    os.environ["DATABRICKS_TOKEN"] = token
    start = time.perf_counter()
    import mlflow  # heavy; imported only when this probe runs

    imported = time.perf_counter()
    mlflow.set_tracking_uri("databricks")
    mlflow.set_experiment(experiment_id=experiment_id)
    ready = time.perf_counter()
    with mlflow.start_span(name="gateway.call", span_type="CHAT_MODEL") as span:
        span.set_attributes(
            {
                "gw.provider": "anthropic",
                "gw.model": "probe",
                "gw.input_tokens": 261,
                "gw.output_tokens": 11,
                "gw.origin": origin,
            }
        )
        trace_id = span.trace_id
    # The reply to a real call would wait for this, so it is timed.
    mlflow.flush_trace_async_logging()
    done = time.perf_counter()
    return {
        "trace_id": str(trace_id)[:200],
        "mlflow_version": str(mlflow.__version__)[:20],
        "import_ms": round((imported - start) * 1000),
        "setup_ms": round((ready - imported) * 1000),
        "write_ms": round((done - ready) * 1000),
    }
