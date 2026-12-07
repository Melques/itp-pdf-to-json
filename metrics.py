import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import psutil


class RunLog:
    """One writer per run; a CPU percentage of 100 means one logical core."""

    def __init__(self, base, context):
        self.id = uuid.uuid4().hex
        folder = base / "runs" / self.id
        folder.mkdir(parents=True)
        self.stream = (folder / "events.jsonl").open("w", encoding="utf-8", buffering=1)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.proc = psutil.Process()
        self.baseline = {}
        self.context = context
        self.page = None
        self.peak = 0
        self.samples = 0
        self.started = self.last = time.monotonic()
        self.thread = threading.Thread(target=self.monitor, daemon=True)

    def event(self, event, **values):
        record = dict(
            time=datetime.now(timezone.utc).isoformat(),
            event=event,
            page=self.page,
            **values
        )
        with self.lock:
            self.stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def sample(self):
        now = time.monotonic()
        rss = 0
        cpu = 0
        read = written = 0
        active = {}
        for proc in [self.proc] + self.proc.children(recursive=True):
            try:
                with proc.oneshot():
                    times = proc.cpu_times()
                    io = proc.io_counters()
                    rss += proc.memory_info().rss
                    key = (proc.pid, proc.create_time())
                    current = (times.user + times.system, io.read_bytes, io.write_bytes)
                    prev = self.baseline.get(
                        key, current if proc == self.proc else (0, 0, 0)
                    )
                    cpu += max(0, current[0] - prev[0])
                    read += max(0, current[1] - prev[1])
                    written += max(0, current[2] - prev[2])
                    active[key] = current
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        self.baseline = active
        self.peak = max(self.peak, rss)
        self.samples += 1
        self.event(
            "load",
            process_cpu_pct=round(100 * cpu / max(now - self.last, 0.001), 2),
            process_tree_rss_bytes=rss,
            read_bytes_delta=read,
            write_bytes_delta=written,
            host_available_bytes=psutil.virtual_memory().available,
            host_cpu_pct=psutil.cpu_percent(),
        )
        self.last = now

    def monitor(self):
        while not self.stop.wait(1):
            self.sample()

    def __enter__(self):
        self.event(
            "start", run=self.id, cpu_count=os.cpu_count(), settings=self.context
        )
        self.sample()
        self.thread.start()
        return self

    def __exit__(self, kind, error, trace):
        self.stop.set()
        self.thread.join()
        self.sample()
        self.event(
            "end",
            status="failed" if error else "ok",
            error=str(error) if error else None,
            seconds=round(time.monotonic() - self.started, 3),
            peak_rss_bytes=self.peak,
            samples=self.samples,
        )
        self.stream.close()
