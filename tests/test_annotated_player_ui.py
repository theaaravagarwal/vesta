"""Small contract checks for the dependency-free annotation player helpers."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLAYER = ROOT / "static" / "annotated-player.js"


class AnnotatedPlayerUiTests(unittest.TestCase):
    def node(self, expression: str):
        try:
            result = subprocess.run(
                ["node", "-e", expression], cwd=ROOT, text=True, capture_output=True, check=True
            )
        except FileNotFoundError:
            self.skipTest("node is unavailable")
        return json.loads(result.stdout)

    def test_nearest_prior_frame_never_uses_future_observation(self):
        result = self.node(
            "const p=require('./static/annotated-player.js');"
            "console.log(JSON.stringify([p.priorFrame([{t:1},{t:2}],1.5),p.currentFrame([{t:1}],1.3)]));"
        )
        self.assertEqual(result, [{"t": 1}, None])

    def test_clean_demo_hides_expected_and_suppressed_events(self):
        result = self.node(
            "const p=require('./static/annotated-player.js');"
            "console.log(JSON.stringify(p.visibleEvents([{kind:'detected'},{kind:'expected'},{kind:'suppressed'}],'demo')));"
        )
        self.assertEqual(result, [{"kind": "detected"}])

    def test_trails_break_when_observations_have_a_gap(self):
        result = self.node(
            "const p=require('./static/annotated-player.js');"
            "console.log(JSON.stringify(p.trailSegments([{t:0,tracks:[{id:'a',box:[0,0,.1,.1]}]},"
            "{t:.1,tracks:[{id:'a',box:[.1,0,.2,.1]}]},{t:.5,tracks:[{id:'a',box:[.2,0,.3,.1]}]}],'a',.5)));"
        )
        self.assertEqual([len(segment) for segment in result], [2])


if __name__ == "__main__":
    unittest.main()
