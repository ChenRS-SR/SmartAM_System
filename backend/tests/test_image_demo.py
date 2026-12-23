import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

import cv2
import numpy as np
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import image_demo as demo


class ImageDemoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "images"
        self.override = Path(self.tmp.name) / "local.json"
        self.points = {ch: [[2, 2], [29, 2], [29, 21], [2, 21]] for ch in demo.CHANNELS}
        for folder in demo.CHANNELS.values():
            (self.root / folder).mkdir(parents=True)
            for layer in range(3):
                for phase in ("before", "after"):
                    if layer == 2 and phase == "after":
                        continue
                    path = self.root / folder / f"L{layer:04d}_{phase}_20260314_1643{layer:02d}_001.png"
                    image = np.full((24, 32, 3), 40 if phase == "before" else 210, np.uint8)
                    cv2.imencode(".png", image)[1].tofile(path)
        output = self.root / "CH1" / "output"
        output.mkdir()
        (output / "calibration_points.json").write_text(json.dumps(self.points))
        root_patch = patch.object(demo, "source_root", return_value=self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        path_patch = patch.object(demo, "calibration_file", return_value=self.override)
        path_patch.start()
        self.addCleanup(path_patch.stop)
        self.addCleanup(demo.catalog.cache_clear)
        self.addCleanup(demo.image_sizes.cache_clear)
        self.addCleanup(demo.image_bytes.cache_clear)
        self.addCleanup(demo.layer_diagnosis.cache_clear)

    def test_power_diagnosis_uses_printed_after_for_three_channels(self):
        manifest = demo.replay_manifest(demo.DEMO_DEVICE)
        result = {"label": "HEW", "confidence": 0.98}
        doc, _ = demo.load_calibration(self.root)
        after_paths = demo.catalog(self.root)[0]["after"][1]
        rgb = [demo.rectify(demo.decode(after_paths[ch]), ch, doc) for ch in ("CH1", "CH2")]
        with patch.object(demo, "select_melted_capture", return_value=("after", rgb)), \
                patch("slm_control.diagnosis.classify_power", return_value=result) as classify:
            diagnosis = demo.diagnose_layer(demo.DEMO_DEVICE, 0, manifest["calibration"]["revision"])
        images = classify.call_args.args[0]
        self.assertEqual(len(images), 3)
        self.assertTrue(all(image.shape == (600, 800, 3) for image in images))
        self.assertTrue(all(image.mean() > 100 for image in images))
        self.assertEqual(diagnosis["label"], "HEW")
        self.assertEqual(diagnosis["layer"], 0)
        self.assertEqual(diagnosis["source"], "historical-image-demo")
        self.assertEqual(diagnosis["imagePhase"], "after")

    def test_unconfirmed_stage_is_not_classified(self):
        manifest = demo.replay_manifest(demo.DEMO_DEVICE)
        with patch("slm_control.diagnosis.classify_power") as classify:
            diagnosis = demo.diagnose_layer(demo.DEMO_DEVICE, 0, manifest["calibration"]["revision"])
        classify.assert_not_called()
        self.assertEqual(diagnosis["label"], "review")
        self.assertIsNone(diagnosis["imagePhase"])

    def test_selects_exposed_surface_even_with_reversed_filename(self):
        # A visibly textured exposed surface versus a nearly uniform powder bed.
        rng = np.random.default_rng(12)
        bed = rng.integers(120, 135, (600, 800, 1), dtype=np.uint8).repeat(3, axis=2)
        melted = rng.integers(75, 205, (600, 800, 1), dtype=np.uint8).repeat(3, axis=2)
        for expected in demo.PHASES:
            phases = {phase: ("stamp", {ch: phase for ch in demo.CHANNELS}) for phase in demo.PHASES}
            with patch.object(demo, "decode", side_effect=lambda phase: melted if phase == expected else bed), \
                    patch.object(demo, "rectify", side_effect=lambda image, *_: image):
                selected = demo.select_melted_capture(phases, {})
            self.assertEqual(selected[0], expected)

        blocked = melted.copy()
        blocked[:180] = 20
        with patch.object(demo, "decode", side_effect=lambda phase: blocked if phase == "after" else bed), \
                patch.object(demo, "rectify", side_effect=lambda image, *_: image):
            self.assertIsNone(demo.select_melted_capture(phases, {}))

    def test_complete_layers_zero_and_actual_phase(self):
        manifest = demo.replay_manifest(demo.DEMO_DEVICE)
        self.assertEqual([item["layer"] for item in manifest["layers"]], [0, 1])
        self.assertTrue(manifest["calibration"]["available"])
        before = demo.frame_image(demo.DEMO_DEVICE, 0, "before", "CH1")
        after = demo.frame_image(demo.DEMO_DEVICE, 0, "after", "CH1")
        read = lambda response: cv2.imdecode(np.frombuffer(response.body, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(read(before).shape, (600, 800, 3))
        self.assertLess(read(before).mean(), read(after).mean())
        raw = demo.frame_image(demo.DEMO_DEVICE, 0, "before", "CH2", view="raw")
        self.assertEqual(read(raw).shape, (24, 32, 3))

    def test_import_and_revision(self):
        previous = demo.replay_manifest(demo.DEMO_DEVICE)["calibration"]["revision"]
        new = {**self.points, "CH3": []}
        info = demo.import_calibration(demo.DEMO_DEVICE, new)
        self.assertTrue(self.override.exists())
        self.assertNotEqual(info["revision"], previous)
        with self.assertRaises(HTTPException):
            demo.frame_image(demo.DEMO_DEVICE, 0, "before", "CH3", rev=previous)
        result = demo.frame_image(demo.DEMO_DEVICE, 0, "before", "CH3", rev=info["revision"])
        self.assertEqual(cv2.imdecode(np.frombuffer(result.body, np.uint8), cv2.IMREAD_COLOR).shape, (600, 800, 3))

    def test_photo_registration_is_task_specific(self):
        item = demo.registered_photo_slice("task_20260314_164031")
        self.assertEqual(item["representation"], "photo-representative")
        self.assertEqual([region["id"] for region in item["regions"]],
                         ["region-1", "region-2", "region-3", "region-4"])
        self.assertIsNone(demo.registered_photo_slice("different-print"))

    def test_invalid_or_other_device(self):
        with self.assertRaises(HTTPException):
            demo.replay_manifest("another")
        with self.assertRaises(HTTPException):
            demo.import_calibration(demo.DEMO_DEVICE, {"CH1": [[0, 0]]})
        self.assertFalse(self.override.exists())


if __name__ == "__main__":
    unittest.main()
