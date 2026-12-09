import asyncio
import sys

import pytest

from backend.services.project_engines import _run_process
from backend.services import project_resources as resources


def test_versioned_trailer_preserves_old_logs_and_rejects_invalid_records():
    assert not resources.read_log_resources(b"old log\n").stages
    assert not resources.read_log_resources(b"log\nHelix direct-process samples v1: {\"stages\":[{}]}\n").stages
    stage = resources.StageResources(phase="docking", samples=2, observed_cpu_seconds=None, peak_sampled_rss_bytes=1024)
    log = resources.log_with_resources(b"x" * 1000, (stage,), 260)
    assert len(log) == 260 and log.startswith(b"x")
    assert resources.read_log_resources(log).stages == (stage,)
    assert not resources.read_log_resources(resources.log_with_resources(b"log", (stage, stage), 2000)).stages


def test_two_direct_processes_are_sampled_independently(tmp_path):
    if resources.psutil is None:
        pytest.skip("psutil is unavailable")

    async def both():
        async def child(label, mib):
            sampler = resources.DirectProcessSampler("docking")
            directory = tmp_path / label
            directory.mkdir()
            code = (f"a=bytearray({mib}*1024*1024); "
                    "a[::4096]=b'a'*len(a[::4096]); "
                    "import time; end=time.monotonic()+0.8\n"
                    "while time.monotonic()<end: sum(range(10000))\n")
            status, error = await _run_process([sys.executable, "-c", code], directory, "child.log", label,
                                               asyncio.Event(), 20, sampler=sampler)
            assert (status, error) == ("succeeded", None)
            return sampler.result()[0]

        return await asyncio.gather(child("small", 2), child("large", 65))

    small, large = asyncio.run(both())
    assert small.samples >= 2 and large.samples >= 2
    assert small.observed_cpu_seconds > 0 and large.observed_cpu_seconds > 0
    assert large.peak_sampled_rss_bytes - small.peak_sampled_rss_bytes > 40 * 1024 * 1024


def test_missing_counters_and_prelaunch_cancellation_do_not_manufacture_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "psutil", None)

    async def exercise():
        sampler = resources.DirectProcessSampler("docking")
        cancelled = asyncio.Event()
        cancelled.set()
        assert (await _run_process([sys.executable, "-c", "pass"], tmp_path, "cancelled.log", "test",
                                   cancelled, 5, sampler=sampler))[0] == "cancelled"
        assert not sampler.result()
        cancelled.clear()
        assert (await _run_process([sys.executable, "-c", "print('ok')"], tmp_path, "normal.log", "test",
                                   cancelled, 5, sampler=sampler))[0] == "succeeded"
        assert not sampler.result()

    asyncio.run(exercise())
