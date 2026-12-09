"""Best-effort samples of a single, directly launched docking process."""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

try:
    import psutil
except ImportError:  # The engine still works in a backend without optional process counters.
    psutil = None


SAMPLE_INTERVAL = 0.1
_TRAILER = b"\nHelix direct-process samples v1: "
_MAX_TRAILER = 2048
Phase = Literal["autogrid", "docking"]


class StageResources(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    phase: Phase
    samples: Annotated[int, Field(strict=True, ge=2)]
    observed_cpu_seconds: Annotated[FiniteFloat, Field(gt=0)] | None
    peak_sampled_rss_bytes: Annotated[int, Field(strict=True, gt=0)]


class AttemptResources(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    method: Literal["direct-process-sampling-v1"] = "direct-process-sampling-v1"
    stages: tuple[StageResources, ...] = Field(max_length=2)


def log_with_resources(log: bytes, stages: tuple[StageResources, ...], limit: int) -> bytes:
    # Every new attempt log ends with our own record, even when no counter was available.
    data = AttemptResources(stages=stages).model_dump_json().encode("ascii")
    trailer = _TRAILER + data + b"\n"
    return log[:limit - len(trailer)] + trailer


def read_log_resources(log: bytes) -> AttemptResources:
    suffix = log[-_MAX_TRAILER:]
    _, marker, value = suffix.rpartition(_TRAILER)
    if marker and value.endswith(b"\n") and b"\n" not in value[:-1]:
        try:
            decoded = AttemptResources.model_validate(json.loads(value))
            if len({row.phase for row in decoded.stages}) == len(decoded.stages):
                return decoded
        except (ValidationError, ValueError):
            pass
    return AttemptResources(stages=())


class DirectProcessSampler:
    def __init__(self, phase: Phase):
        self.phase = phase
        self.samples = 0
        self.cpu_seconds = 0.0
        self.peak_rss_bytes = 0

    async def observe(self, proc: subprocess.Popen) -> None:
        if psutil is None:
            return
        try:
            if proc.poll() is not None:
                return
            target = psutil.Process(proc.pid)
            while proc.poll() is None:
                if not target.is_running():
                    return
                times = target.cpu_times()
                rss = target.memory_info().rss
                if proc.poll() is not None or not target.is_running():
                    return
                cpu = times.user + times.system
                if math.isfinite(cpu) and cpu >= 0 and rss > 0:
                    self.samples += 1
                    self.cpu_seconds = max(self.cpu_seconds, cpu)
                    self.peak_rss_bytes = max(self.peak_rss_bytes, rss)
                await asyncio.sleep(SAMPLE_INTERVAL)
        except (psutil.Error, OSError, NotImplementedError):
            # A disappearing/unsupported counter cannot change the run result.
            return

    def result(self) -> tuple[StageResources, ...]:
        if self.samples < 2:
            return ()
        return (StageResources(phase=self.phase, samples=self.samples,
                               observed_cpu_seconds=self.cpu_seconds or None,
                               peak_sampled_rss_bytes=self.peak_rss_bytes),)
