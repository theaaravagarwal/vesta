import unittest

import cv2
import numpy as np

from behavior.tamper import TamperMonitor

K = 3


def scene(seed=1):
    rng = np.random.default_rng(seed)
    img = np.full((180, 320), 110, np.uint8)
    for _ in range(40):
        x, y = int(rng.integers(0, 280)), int(rng.integers(0, 150))
        cv2.rectangle(img, (x, y), (x + int(rng.integers(8, 40)), y + int(rng.integers(8, 30))),
                      int(rng.integers(0, 255)), -1)
    return img


class TamperTests(unittest.TestCase):
    def monitor(self):
        m = TamperMonitor(confirm=K, warmup=3)
        for _ in range(3):
            self.assertIsNone(m.update(scene()))
        return m

    def run_frames(self, m, frame, n):
        return [m.update(frame) for _ in range(n)]

    def test_normal_frames_no_notice(self):
        m = self.monitor()
        self.assertEqual(self.run_frames(m, scene(), 10), [None] * 10)

    def test_covered_once_not_repeated(self):
        m = self.monitor()
        out = self.run_frames(m, np.zeros((180, 320), np.uint8), 8)
        self.assertEqual(out, [None, None, "covered"] + [None] * 5)

    def test_defocused(self):
        m = self.monitor()
        blurred = cv2.GaussianBlur(scene(), (0, 0), 6)
        self.assertEqual([x for x in self.run_frames(m, blurred, 5) if x], ["defocused"])

    def test_repointed(self):
        m = self.monitor()
        moved = np.roll(scene(), (40, 90), axis=(0, 1))
        self.assertEqual([x for x in self.run_frames(m, moved, 5) if x], ["repointed"])
        m2 = self.monitor()
        rotated = cv2.warpAffine(scene(), cv2.getRotationMatrix2D((160, 90), 25, 1.0), (320, 180))
        self.assertEqual([x for x in self.run_frames(m2, rotated, 5) if x], ["repointed"])

    def test_dark_scene_matching_dark_reference_is_not_tamper(self):
        dark = (scene() * 0.2).astype(np.uint8)
        m = TamperMonitor(confirm=K, warmup=3)
        out = [m.update(dark) for _ in range(10)]
        self.assertEqual(out, [None] * 10)

    def test_single_glitch_ignored(self):
        m = self.monitor()
        out = [m.update(np.zeros((180, 320), np.uint8))] + self.run_frames(m, scene(), 5)
        self.assertEqual(out, [None] * 6)

    def test_recovery_then_second_episode(self):
        m = self.monitor()
        black = np.zeros((180, 320), np.uint8)
        got = [x for x in self.run_frames(m, black, 4) if x]
        self.assertEqual(self.run_frames(m, scene(), K), [None] * K)  # K healthy checks clear it
        got += [x for x in self.run_frames(m, black, 4) if x]
        self.assertEqual(got, ["covered", "covered"])


if __name__ == "__main__":
    unittest.main()
