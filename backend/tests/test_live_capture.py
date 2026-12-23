import csv
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import patch
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_capture import LiveCapture
from slm_control.native_acquisition import DeviceConfig, NativeAcquisition, LayerTrigger


class LiveCaptureTests(unittest.TestCase):
    def test_recoater_short_turnaround_and_long_layer_gap(self):
        trigger = LayerTrigger(.5, True, 3.0)
        # Recorded on the machine: layer 26 had only 0.403 s between movements.
        samples = [(0, 0), (3.1, 0), (4, 10), (6.945, 0), (7.348, 10), (10.268, 0),
                   (23.042, 10), (25.66, 0), (26.658, 10), (29.278, 0)]
        results = [(t, phase) for t, magnitude in samples if (phase := trigger.update(magnitude, t))]
        self.assertEqual(results, [(4, "after"), (10.268, "before"), (23.042, "after"), (29.278, "before")])

    def test_recoater_resynchronizes_after_missed_return(self):
        trigger = LayerTrigger(.5, True, 3.0)
        self.assertIsNone(trigger.update(0, 0))
        self.assertIsNone(trigger.update(0, 3.1))
        self.assertEqual(trigger.update(10, 4), "after")
        self.assertIsNone(trigger.update(0, 7))
        self.assertIsNone(trigger.update(0, 7.2))
        # A long quiet interval means a new layer, even if the second event was missed.
        self.assertEqual(trigger.update(10, 20), "after")
        self.assertTrue(trigger.skipped_cycle)
        self.assertIsNone(trigger.update(0, 22.5))
        self.assertIsNone(trigger.update(10, 22.9))
        self.assertEqual(trigger.update(0, 25.6), "before")
    def prepare(self, config):
        native = NativeAcquisition(config)
        tick = monotonic()
        rng = np.random.default_rng(12)
        images = [rng.integers(80, 180, (600, 800, 3), dtype=np.uint8) for _ in range(3)]
        native.frames = [(tick, image, None) for image in images]
        native.sample = (tick, {}, 0.0)
        native.start_recording()
        return native, images

    def test_no_save_still_collects_and_pins_defect_and_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            native, imgs = self.prepare(DeviceConfig(save_data=False, save_dir=folder, after_lookback_ms=0))
            self.assertIsNone(native.folder)
            tick = monotonic()
            native.frames = [(tick, image, None) for image in imgs]
            native._collect((None, 7, "after", datetime.now(), tick))
            group = native.take()
            self.assertEqual(group["layer"], 7)
            self.assertEqual(len(group["frames"]), 3)
            self.assertTrue(native.jobs.empty())
            self.assertEqual(list(Path(folder).iterdir()), [])

            service = LiveCapture()
            service.native = native
            service.run_id = "test-run"
            with patch("live_capture.rectify", side_effect=lambda img, *_: img),                     patch("live_capture.obstructed_or_scanning", return_value=False),                     patch("slm_control.part_diagnosis.classify_part", side_effect=[
                        {"label": "HEW", "confidence": .99},
                        {"label": "normal", "confidence": .94},
                        {"label": "normal", "confidence": .96},
                    ]):
                service._process_group("test-run", group, {})
                before = service.comparison["before"]
                self.assertEqual(service.comparison["status"], "发现缺陷 · 等待调控")
                self.assertTrue(service.note_parameter_accepted())
                self.assertEqual(service.comparison["status"], "参数已受理 · 等待现场操作完成")
                service._process_group("test-run", {**group, "layer": 8}, {})
                self.assertIsNone(service.comparison["after"])
                self.assertTrue(service.note_control())
                recovered = {**group, "layer": 9,
                             "trigger_time": (datetime.now()+timedelta(seconds=2)).isoformat(timespec="milliseconds")}
                service._process_group("test-run", recovered, {})
            result = service.status()
            self.assertEqual(result["comparison"]["after"]["layer"], 9)
            self.assertIn("调控成功", result["comparison"]["status"])
            after = result["comparison"]["after"]
            service.images.clear()  # buffer eviction must not lose the critical evidence
            for row in (before, after):
                self.assertIsNotNone(service.image("test-run", row["captureId"], "CH1", "corrected"))
            self.assertEqual(list(Path(folder).iterdir()), [])
            native.groups.task_done()
            native.stop_recording()

    def test_save_creates_original_capture_files_and_csv_columns(self):
        with tempfile.TemporaryDirectory() as folder:
            native, imgs = self.prepare(DeviceConfig(save_data=True, save_dir=folder, after_lookback_ms=0))
            thermal = {"frame": np.ones((20, 30), dtype=np.float32), "frame_id": 1,
                       "temp_min": 20., "temp_max": 30., "temp_avg": 25.}
            tick = monotonic()
            native.frames = [(tick, imgs[0], None), (tick, imgs[1], None), (tick, imgs[2], thermal)]
            stamp = datetime(2026, 12, 22, 12, 0, 0, 123000)
            native._collect((native.folder, 7, "after", stamp, tick))
            group = native.take()
            self.assertEqual(group["layer"], 7)
            job = native.jobs.get_nowait()
            native._write_group(*job[1:])
            native.jobs.task_done()
            native.groups.task_done()
            name = "L0007_before_20261222_120000_123"
            for channel in ("CH1", "CH2", "CH3"):
                image = native.folder/"images"/channel/(name+".png")
                self.assertTrue(image.is_file())
                self.assertTrue(cv2.imdecode(np.fromfile(image, np.uint8), cv2.IMREAD_COLOR) is not None)
            with np.load(native.folder/"images/CH3_Data"/(name+".npz"), allow_pickle=True) as data:
                self.assertEqual(data["thermal_data"].shape, (20, 30))
                self.assertEqual(data["metadata"].item()["temp_max"], 30.)
            with (native.folder/"csv_data/main_data.csv").open(encoding="utf-8") as stream:
                rows = list(csv.DictReader(stream))
                self.assertEqual(rows[0]["trigger_type"], "powder_before")
                self.assertEqual(rows[0]["image_name_CH1"], name+".png")
            native.stop_recording()

    def test_printed_image_comes_from_before_recoater_motion(self):
        native, imgs = self.prepare(DeviceConfig(after_lookback_ms=300))
        tick = monotonic()
        for index, img in enumerate(imgs):
            native.frame_history[index].extend([
                (tick - .46, img, None),
                (tick - .31, img, None),
                (tick - .10, np.zeros_like(img), None),
            ])
            native.frames[index] = (tick, np.zeros_like(img), None)
        native._collect((None, 1, "after", datetime.now(), tick))
        group = native.take()
        self.assertTrue(all(-320 <= delta <= -300 for delta in group["channel_delta_ms"]))
        self.assertTrue(all(np.array_equal(frame[1], img) for frame, img in zip(group["frames"], imgs)))
        native.groups.task_done()
        native.stop_recording()

    def test_automatic_power_adjustment_requires_armed_target_and_real_receipt(self):
        native, imgs = self.prepare(DeviceConfig(after_lookback_ms=0))
        service = LiveCapture()
        service.native = native
        service.run_id = "automatic"
        service.automation = {"enabled": True, "part_id": 0, "normal_power": 120, "message": ""}
        group = {"layer": 7, "phase": "after", "trigger_time": datetime.now().isoformat(timespec="milliseconds"),
                 "frames": native.frames}
        parts = {"parts": [{"part_id": 0, "fill_power": 130, "fill_speed": 1000, "scan_spacing": .08}] + [{"part_id": i, "fill_power": 120} for i in range(4, 8)]}
        with patch("live_capture.rectify", side_effect=lambda img, *_: img), patch("live_capture.obstructed_or_scanning", return_value=False), patch("slm_control.part_diagnosis.classify_part", return_value={"label": "HEW", "confidence": .99}), patch("slm_control.manual.manual_parts", return_value=parts), patch("slm_control.manual.send_manual_parameters", return_value={"ok": True}) as send:
            service._process_group("automatic", group, {})
        request = send.call_args.args[0]
        self.assertEqual((request.part_id, request.fill_power, request.fill_speed, request.scan_spacing), (0, 120, 1000, .08))
        self.assertTrue(service.comparison["autoAccepted"])
        self.assertIn("等待复检", service.comparison["status"])
        native.stop_recording()

    def test_live_calibration_freezes_original_dimensions_and_applies_points(self):
        native, imgs = self.prepare(DeviceConfig(after_lookback_ms=0))
        native.stop_recording()
        service = LiveCapture()
        service.native = native
        sample = service.freeze_calibration_frames()
        for ch in ("CH1", "CH2"):
            data = service.calibration_frame(sample["id"], ch)
            decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(list(decoded.shape[1::-1]), sample["channels"][ch]["size"])
        info = service.import_calibration({"CH1": [[10, 10], [790, 10], [790, 590], [10, 590]],
                                           "CH2": [[10, 10], [790, 10], [790, 590], [10, 590]]})
        self.assertTrue(info["available"])
        self.assertEqual(service.calibration["ir_mode"], "fit")


if __name__ == "__main__":
    unittest.main()
