"""Manual recipe requests exercise the real API contract without contacting hardware."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi import HTTPException
from slm_control.manual import manual_config, manual_parts, send_manual_parameters, ManualRecipeRequest


class ManualControlTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SLM_MANUAL_DEVICE_ID": "real-device"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.hardware = Mock()
        self.hardware.offline = False
        self.hardware.parts_fallback = False
        self.hardware.powder_amount = .06
        self.hardware.get_parts.return_value = [
            {"part_id": 0, "name": "part 0", "fill_power": 120, "fill_speed": 1000, "scan_spacing": .08}
        ]
        self.hardware.set_fill_params.return_value = True
        self.hardware.set_powder_amount.return_value = True
        replacement = patch("slm_control.manual.SLMApiClient", return_value=self.hardware)
        self.factory = replacement.start()
        self.addCleanup(replacement.stop)
        self.recipe = {
            "device_id": "real-device", "part_id": 0, "fill_power": 130, "fill_speed": 1000,
            "scan_spacing": .08, "expected": {"fill_power": 120, "fill_speed": 1000, "scan_spacing": .08}
        }

    def send(self, **changes):
        return send_manual_parameters(ManualRecipeRequest(**{**self.recipe, **changes}))

    def assert_http_error(self, status, call):
        with self.assertRaises(HTTPException) as caught:
            call()
        self.assertEqual(caught.exception.status_code, status)

    def test_config_and_wrong_device_do_not_contact_hardware(self):
        self.assertFalse(manual_config("other")["bound"])
        self.assert_http_error(409, lambda: manual_parts("other"))
        self.assert_http_error(409, lambda: self.send(device_id="other"))
        self.factory.assert_not_called()

    def test_read_and_send_part_zero(self):
        self.assertEqual(manual_parts("real-device")["parts"][0]["part_id"], 0)
        response = self.send(powder_amount=3)
        self.assertTrue(response["ok"], response)
        self.hardware.set_fill_params.assert_called_once_with(0, 130, 1000, .08)
        self.hardware.set_powder_amount.assert_called_once_with(3)

    def test_device_powder_amount_without_print_parts(self):
        self.hardware.get_parts.return_value = []
        result = manual_parts("real-device")
        self.assertEqual(result["parts"], [])
        self.assertEqual(result["powder_amount"], .06)

    def test_powder_only_and_optional_powder(self):
        self.assertTrue(self.send(fill_power=120, powder_amount=3)["ok"])
        self.hardware.set_fill_params.assert_not_called()
        self.hardware.set_powder_amount.reset_mock()
        self.assertTrue(self.send()["ok"])
        self.hardware.set_powder_amount.assert_not_called()

    def test_failed_fill_does_not_send_powder(self):
        self.hardware.set_fill_params.return_value = False
        result = self.send(powder_amount=3)
        self.assertFalse(result["ok"])
        self.hardware.set_powder_amount.assert_not_called()

    def test_stale_or_offline_or_out_of_range_is_rejected(self):
        self.assert_http_error(422, lambda: self.send(fill_power=999))
        self.hardware.get_parts.return_value[0]["fill_power"] = 140
        self.assert_http_error(409, self.send)
        self.hardware.offline = True
        self.hardware.parts_fallback = True
        self.assert_http_error(503, lambda: manual_parts("real-device"))
        self.assert_http_error(503, self.send)
        self.hardware.set_fill_params.assert_not_called()
        self.hardware.set_powder_amount.assert_not_called()


if __name__ == "__main__":
    unittest.main()
