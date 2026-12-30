"""모델 올리고 내리기 테스트 (모델 파일 없이).

    docker exec read-me-local_models-1 python -m unittest test_main
"""

import time
import unittest
from unittest import mock

import main

A, B = "BAAI/bge-m3", "nlpai-lab/KURE-v1"


class SelectTest(unittest.TestCase):
    def setUp(self):
        main._loaded.clear()
        main._state.update(loading=None, error=None)
        main._last_used = 0.0

        def fake_load(name):
            if name not in main._loaded:
                main._unload()
                main._loaded[name] = object()

        class Inline:       # 스레드 대신 바로 실행
            def __init__(self, target, daemon):
                self.start = target

        for p in (mock.patch.object(main, "_load", side_effect=fake_load), mock.patch.object(main.threading, "Thread", Inline)):
            p.start()
        self.addCleanup(mock.patch.stopall)

    def test_follows_selection(self):
        self.assertEqual(main.select(A, True), "switching")
        self.assertEqual(list(main._loaded), [A])
        self.assertEqual(main.select(A, False), "ready")
        main.select(B, True)
        self.assertEqual(list(main._loaded), [B])       # 항상 하나만
        main.select(None, True)
        self.assertEqual(list(main._loaded), [])
        self.assertEqual(main.select(None, False), "ready")

    def test_periodic_sync_does_not_disturb_benchmark(self):
        main._loaded[B] = object()
        main._last_used = time.monotonic()
        self.assertEqual(main.select(A, False), "deferred")
        self.assertEqual(list(main._loaded), [B])
        main._last_used -= main.DEFER_SECONDS + 1
        self.assertEqual(main.select(A, False), "switching")
        self.assertEqual(list(main._loaded), [A])

    def test_periodic_sync_waits_while_loading(self):
        main._state["loading"] = A
        self.assertEqual(main.select(A, False), "deferred")


if __name__ == "__main__":
    unittest.main()
