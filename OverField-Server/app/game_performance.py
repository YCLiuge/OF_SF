"""Bounded, opt-in timing for native gameplay and SQLite."""
from bisect import bisect_left
from collections import defaultdict
from contextlib import contextmanager
import json
import logging
import os
from threading import Lock, local
from time import monotonic, perf_counter_ns


_log = logging.getLogger("overfield.performance")
_LIMITS_MS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 50, 100, 250, 500, 1000)
_LIMITS_NS = tuple(int(ms * 1_000_000) for ms in _LIMITS_MS)
_current = local()


class GamePerformance:
    def __init__(self, directory, sample_every):
        if not _log.handlers:
            _log.addHandler(logging.StreamHandler())
        _log.setLevel(logging.INFO)
        _log.propagate = False
        self.wal_path = directory / "game.sqlite-wal"
        self.sample_every = sample_every
        self.next_report = monotonic() + 30
        self.counter = local()
        self.lock = Lock()
        self.stats = {}

    @classmethod
    def configured(cls, directory):
        every = int(os.getenv("OF_GAME_PERF_SAMPLE_EVERY", "0"))
        if not 0 <= every <= 10000:
            raise ValueError("OF_GAME_PERF_SAMPLE_EVERY must be in 0..10000")
        return cls(directory, every) if every else None

    def request(self, operation, dispatch, *args):
        # Give each connection its own phase to avoid sampling the same packet
        # number from every connection in a synchronized client workload.
        left = getattr(self.counter, "left", None)
        if left is None:
            left = 1 + perf_counter_ns() % self.sample_every
        self.counter.left = left - 1 if left > 1 else self.sample_every
        if left != 1:
            return dispatch(*args)
        spans = defaultdict(int)
        _current.spans = spans
        start = perf_counter_ns()
        try:
            return dispatch(*args)
        finally:
            spans["request"] = perf_counter_ns() - start
            _current.spans = None
            # Merge after releasing gameplay locks, once per sampled request.
            with self.lock:
                stats = self.stats.setdefault(operation, {})
                for stage, duration in spans.items():
                    buckets = stats.get(stage)
                    if buckets is None:
                        buckets = stats[stage] = [0] * (len(_LIMITS_NS) + 1)
                    buckets[bisect_left(_LIMITS_NS, duration)] += 1

    def configuration(self, conn, sender_mode, inventory_workers):
        settings = {}
        for option in ("journal_mode", "synchronous", "cache_size", "page_size", "busy_timeout"):
            settings[option], = conn.execute(f"PRAGMA main.{option}").fetchone()
        settings["wal_autocheckpoint"], = conn.execute("PRAGMA wal_autocheckpoint").fetchone()
        settings.update(send_mode=sender_mode, inventory_read_workers=inventory_workers,
                        sample_every=self.sample_every)
        _log.info("Native performance configuration %s", json.dumps(settings, sort_keys=True))

    def report(self, *, final=False):
        now = monotonic()
        if not final and now < self.next_report:
            return
        self.next_report = now + 30
        with self.lock:
            stats, self.stats = self.stats, {}
        if stats:
            try:
                wal_bytes = self.wal_path.stat().st_size
            except OSError:
                wal_bytes = None
            _log.info("Native performance %s", json.dumps(
                {"bucket_upper_ms": _LIMITS_MS, "overflow_bucket": True,
                 "game_wal_file_bytes": wal_bytes,
                 "requests_by_message_id": {str(message): values for message, values in stats.items()}},
                sort_keys=True))


def timed_lock(lock, stage):
    spans = getattr(_current, "spans", None)
    return lock if spans is None else _measure_lock(lock, stage, spans)


def acquire(lock, stage):
    spans = getattr(_current, "spans", None)
    if spans is None:
        lock.acquire()
        return
    start = perf_counter_ns()
    lock.acquire()
    spans[stage + "_wait"] += perf_counter_ns() - start


def wait_for_batch(event):
    spans = getattr(_current, "spans", None)
    if spans is None:
        event.wait()
        return
    start = perf_counter_ns()
    event.wait()
    spans["batch_queue_wait"] += perf_counter_ns() - start


@contextmanager
def _measure_lock(lock, stage, spans):
    start = perf_counter_ns()
    with lock:
        acquired = perf_counter_ns()
        try:
            yield
        finally:
            spans[stage + "_hold"] += perf_counter_ns() - acquired
            spans[stage + "_wait"] += acquired - start


def timed_transaction(conn):
    spans = getattr(_current, "spans", None)
    return conn if spans is None else _measure_transaction(conn, spans)


@contextmanager
def _measure_transaction(conn, spans):
    start = perf_counter_ns()
    finish = None
    try:
        with conn:
            try:
                yield
            finally:
                finish = perf_counter_ns()
                active = conn.in_transaction
    finally:
        if finish is not None:
            spans["database_scope"] += finish - start
            if active:
                spans["transaction_exit"] += perf_counter_ns() - finish
