import unittest
from behavior.fence_geometry import validate_fences, validate_scene_revision, assess_candidate_event


class FenceGeometryTests(unittest.TestCase):
    def setUp(self):
        self.fence = {"id":"f1", "label":"north fence", "quad":[[.2,.2],[.8,.2],[.75,.7],[.25,.7]], "protected_side":[.1,.4], "direction":"entering"}
        self.scene = validate_scene_revision({"revision_id":"r1", "approved":True, "fences":[self.fence]})

    def test_normalizes_and_derives_top_edge(self):
        got = validate_fences([self.fence])[0]
        self.assertEqual(got["top_edge"], [[.2,.2],[.8,.2]])

    def test_rejects_degenerate_self_intersecting_and_bad_coords(self):
        for quad in ([[.2,.2],[.8,.2],[.2,.2],[.25,.7]], [[.2,.2],[.8,.2],[.25,.7],[.75,.7]], [[-.1,.2],[.8,.2],[.75,.7],[.25,.7]]):
            with self.assertRaises(ValueError): validate_fences([{**self.fence, "quad":quad}])

    def test_ordinary_near_contact_is_suppressed(self):
        candidate = {"action":"fence_climb_attempt", "geometry_revision_id":"r1", "fence_id":"f1", "direction":"entering",
                     "source_observations":[{"timestamp_s":1,"facts":{"climb_motion":False}}, {"timestamp_s":2,"facts":{"climb_motion":False}}]}
        self.assertEqual(assess_candidate_event(candidate, self.scene)["status"], "suppressed")

    def test_attempt_requires_explicit_climb_motion(self):
        candidate = {"action":"fence_climb_attempt", "geometry_revision_id":"r1", "fence_id":"f1", "direction":"entering",
                     "source_observations":[{"timestamp_s":1,"facts":{"climb_motion":True}}, {"timestamp_s":2,"facts":{"climb_motion":True}}]}
        result = assess_candidate_event(candidate, self.scene)
        self.assertEqual(result["status"], "supported")
        self.assertTrue(result["supported"])

    def test_crossing_requires_traversal(self):
        candidate = {"action":"fence_crossing", "geometry_revision_id":"r1", "fence_id":"f1", "direction":"entering",
                     "source_observations":[{"timestamp_s":1,"facts":{"climb_motion":True}}, {"timestamp_s":2,"facts":{"climb_motion":True}}]}
        self.assertEqual(assess_candidate_event(candidate, self.scene)["reason"], "missing_visible_before_after_traversal")

    def test_wrong_unknown_stale_and_occluded(self):
        base = {"action":"fence_climb_attempt", "geometry_revision_id":"r1", "fence_id":"f1", "direction":"exiting",
                "source_observations":[{"timestamp_s":1,"facts":{"climb_motion":True}}, {"timestamp_s":2,"facts":{"climb_motion":True}}]}
        self.assertEqual(assess_candidate_event(base, self.scene)["reason"], "wrong_or_unknown_direction")
        self.assertEqual(assess_candidate_event({**base, "direction":"entering", "geometry_revision_id":"old"}, self.scene)["reason"], "stale_geometry")
        occluded = {**base, "direction":"entering", "source_observations":[{"timestamp_s":1,"facts":{"climb_motion":True,"occluded":True}}, {"timestamp_s":2,"facts":{"climb_motion":True}}]}
        self.assertEqual(assess_candidate_event(occluded, self.scene)["status"], "inspector_only")

    def test_schema_requires_approval(self):
        with self.assertRaises(ValueError): validate_scene_revision({"revision_id":"r1", "approved":False, "fences":[]})


if __name__ == "__main__": unittest.main()
