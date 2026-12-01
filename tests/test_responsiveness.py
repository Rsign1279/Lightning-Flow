import threading
import time
from types import SimpleNamespace

import numpy as np

from lightningflow import app
from lightningflow.app import Dictation, Session, SignalQueue
from lightningflow.cli import parser


class Recorder:
    provider = 'CUDA / CTranslate2'; load_ms = 0

    def __init__(self, *_):
        self.calls = []

    def transcribe(self, audio, **_):
        self.calls.append(len(audio))
        return 'word'


def test_signal_queue_wakes_on_put_only_when_accepted():
    signal = threading.Event()
    jobs = SignalQueue(1, signal)
    jobs.put_nowait(1)
    assert signal.is_set()
    signal.clear()
    try: jobs.put_nowait(2)
    except Exception: pass
    assert not signal.is_set() and jobs.qsize() == 1


def test_preview_is_served_without_waiting_for_poll_timeout(monkeypatch):
    engine_box = {}
    def build(*args):
        engine_box['engine'] = Recorder(*args)
        return engine_box['engine']
    monkeypatch.setattr(app, 'CudaASR', build)
    engine = Dictation(parser().parse_args(['run']))
    waits = []
    real_wait = engine.work.wait
    def wait(timeout=None):
        waits.append(timeout)
        # Stretch the idle wait to 10 s: only the put's event can wake the
        # loop in time, so a regression to timeout polling fails this test.
        return real_wait(10)
    engine.work.wait = wait
    thread = threading.Thread(target=engine.infer); thread.start()
    try:
        assert engine.events.get(timeout=3)[0] == 'ready'
        session = Session(None)
        time.sleep(.05)  # let the loop go idle on the event
        assert waits, 'inference loop never went idle'
        started = time.perf_counter()
        engine.previews.put_nowait((session, 0, np.ones(320, dtype=np.float32)))
        kind, value = engine.events.get(timeout=3)
        assert time.perf_counter() - started < 1
        assert kind == 'preview' and value is session and session.provisional == 'word'
        assert all(timeout == .02 for timeout in waits)
    finally:
        engine.quit.set(); engine.work.set(); thread.join(3)
        assert not thread.is_alive()


def test_final_jobs_keep_priority_and_order_over_previews(monkeypatch):
    monkeypatch.setattr(app, 'CudaASR', Recorder)
    engine = Dictation(parser().parse_args(['run']))
    session = Session(None)
    for size in (320, 640, 960):
        engine.enqueue('chunk', session, SimpleNamespace(audio=np.ones(size, dtype=np.float32), overlapped=False))
    engine.previews.put_nowait((session, 0, np.ones(111, dtype=np.float32)))
    engine.enqueue('finish', session)
    thread = threading.Thread(target=engine.infer); thread.start()
    try:
        seen = []
        while True:
            kind, value = engine.events.get(timeout=3)
            seen.append(kind)
            if kind == 'done': break
        assert seen.count('partial') == 3 and 'preview' not in seen
        assert session.text == 'word word word'
    finally:
        engine.quit.set(); thread.join(3)
