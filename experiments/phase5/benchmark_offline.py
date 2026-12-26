"""Measure separate synthetic hook invocations and cache expiry on Linux.

Run from the repository root with python3 -m experiments.phase5.benchmark_offline.
"""

import hashlib
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from codex_quota_guard._record import Stamp
from codex_quota_guard.deployment import Deployment
from codex_quota_guard.hooks import HookEvent, hook_entry, run_hook
from codex_quota_guard.launcher import Release, _READER_CONFIG
from codex_quota_guard.quota import Binding, PairedBinding, Snapshot, Window, WindowReading
from codex_quota_guard.state_store import Profile, StateStore


_PROFILE = Profile("synthetic-profile", "binding-1", "runtime-1", frozenset({"synthetic-model"}))
_EVENT = HookEvent.POST_TOOL_USE
_PAYLOAD = json.dumps({
    "hook_event_name": _EVENT.value, "model": "synthetic-model", "tool_name": "apply_patch",
    "session_id": "benchmark-session", "turn_id": "benchmark-turn",
}).encode()


def store_for(directory, percent, elapsed):
    wall = 1_800_000_000 + elapsed

    def provider(_):
        with (directory / "synthetic-reads").open("a") as counter:
            counter.write("read\n")
        return Snapshot(
            _PROFILE.binding_id, wall, True,
            WindowReading(Window.FIVE_HOUR, percent, wall + 1000),
            WindowReading(Window.WEEKLY, 20, wall + 10000),
        )

    return StateStore(directory, _PROFILE, provider, clock=lambda: Stamp("synthetic-boot", wall, elapsed))


def summarize(samples):
    p95 = statistics.quantiles(samples, n=20, method="inclusive")[-1]
    return {"n": len(samples), "median_ms": round(statistics.median(samples), 3), "p95_ms": round(p95, 3)}


def measure(directory, percent, ttl):
    store_for(directory, percent, 0).initialize()
    counter = directory / "synthetic-reads"

    def hook(elapsed, expected_reads):
        start = time.perf_counter_ns()
        subprocess.run(
            [sys.executable, "-m", "experiments.phase5.benchmark_offline", str(directory), str(percent), str(elapsed)],
            input=_PAYLOAD, stdout=subprocess.DEVNULL, check=True, timeout=5,
        )
        milliseconds = (time.perf_counter_ns() - start) / 1e6
        if len(counter.read_text().splitlines()) != expected_reads:
            raise RuntimeError("Cache did not refresh exclusively at its boundary")
        return milliseconds

    refresh = [hook(0, 1)]
    hits = []
    for cycle in range(10):
        hits.append(hook((cycle + 1) * ttl - 1, cycle + 1))
        refresh.append(hook((cycle + 1) * ttl, cycle + 2))
    return {"ttl_s": ttl, "reads": len(refresh), "hits": summarize(hits), "refresh": summarize(refresh)}


def no_refresh(_model):
    raise AssertionError("This benchmark must use a warm synthetic cache")


def _json_file(path, data):
    path.touch(mode=0o600, exist_ok=False)
    path.write_text(json.dumps(data), encoding="ascii")


def prepare_bound_benchmark(root, native_size):
    deployment = root / "deployment"
    packages = deployment / "packages"
    editor, reader = root / "editor", root / "reader"
    for folder in (deployment, packages, packages / "native", deployment / "state", editor, reader):
        folder.mkdir(mode=0o700)
    config = reader / "config.toml"
    config.touch(mode=0o600, exist_ok=False)
    config.write_bytes(_READER_CONFIG)
    native = packages / "native/codex"
    # Match the measured ELF's size with synthetic bytes. This file is never executed.
    with native.open("wb") as stream:
        stream.write(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00")
        stream.truncate(native_size)
    native.chmod(0o500)
    shutil.copyfile(sys.executable, packages / "python3")
    (packages / "python3").chmod(0o500)
    (packages / "guard.pyz").touch(mode=0o600)
    (packages / "guard.pyz").write_bytes(b"synthetic bundle")
    files = {"extension.vsix": "0" * 64, "native-package.tar.gz": "0" * 64}
    for name in ("python3", "native/codex", "guard.pyz"):
        with (packages / name).open("rb") as stream:
            files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    release = {"editor": "1.148.0", "extension": "26.1201.41126", "runtime": "0.174.0-alpha.17", "files": files}
    _json_file(deployment / "cqg-approval.json", release)
    pairing = PairedBinding.pair(Binding("benchmark", "synthetic-user", "synthetic-account", _PROFILE.models))
    _json_file(deployment / "cqg-deployment.json", {
        "version": 1, "release": Release.decode(release).generation, "local_id": pairing.local_id,
        "editor": str(editor), "editor_id": [editor.stat().st_dev, editor.stat().st_ino],
        "reader": str(reader), "reader_id": [reader.stat().st_dev, reader.stat().st_ino],
        "models": sorted(pairing.models), "pairing": pairing.record(),
        "thresholds": {"five_hour": vars(_PROFILE.thresholds.five_hour), "weekly": vars(_PROFILE.thresholds.weekly)},
    })
    bound = Deployment.load(deployment)
    store = bound._store(bound.approval)

    def synthetic_read(_):
        now = store.clock().wall
        reset = int(now) + 600
        return Snapshot(pairing.local_id, now, True, WindowReading(Window.FIVE_HOUR, 25, reset),
                        WindowReading(Window.WEEKLY, 20, reset))

    store.reader = synthetic_read
    store.initialize()
    if not store.refresh("synthetic-model").decision.allows_operation:
        raise RuntimeError("Could not seed the synthetic observation")
    return deployment, bound.approval


def measure_bound(root, native_size):
    directory, approval = prepare_bound_benchmark(root, native_size)
    samples = {"adapter_only": [], "with_integrity": []}
    for _ in range(20):
        for variant in samples:
            start = time.perf_counter_ns()
            result = subprocess.run(
                [sys.executable, "-m", "experiments.phase5.benchmark_offline", "--bound-hook",
                 str(directory), approval, variant], input=_PAYLOAD, capture_output=True, check=True, timeout=8,
            )
            samples[variant].append((time.perf_counter_ns() - start) / 1e6)
            if json.loads(result.stdout) != {} or result.stderr:
                raise RuntimeError("Expected a healthy cache hit with no native launch")
    return {"native_bytes": native_size} | {key: summarize(values) for key, values in samples.items()}


def bound_hook(directory, approval, variant):
    def open_store():
        deployment = Deployment.load(directory)
        if variant == "adapter_only":
            return StateStore(directory / "state", deployment.profile, no_refresh)
        store = deployment._store(approval)
        store.reader = no_refresh
        return store

    hook_entry(_EVENT, sys.stdin.buffer, sys.stdout.buffer, open_store)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        for percent, ttl in ((25, 30), (80, 15), (85, 8)):
            with tempfile.TemporaryDirectory(prefix="cqg-benchmark-") as path:
                print(json.dumps(measure(Path(path), percent, ttl)))
    elif len(sys.argv) == 5 and sys.argv[1] == "--bound-hook":
        bound_hook(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    elif len(sys.argv) == 3 and sys.argv[1] == "--bound":
        size = int(sys.argv[2])
        if not 20 <= size <= 512 * 1024 * 1024:
            raise SystemExit("Require the native artifact size in bytes")
        with tempfile.TemporaryDirectory(prefix="cqg-benchmark-") as path:
            print(json.dumps(measure_bound(Path(path), size)))
    elif len(sys.argv) == 4:
        state = store_for(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
        run_hook(_EVENT, sys.stdin.buffer, sys.stdout.buffer, state)
    else:
        raise SystemExit("Invalid benchmark arguments")
