"""Availability detection for AMD's proposed Ryzen AOD kernel driver."""

from pathlib import Path
import tempfile
import unittest

from aod_status import aod_driver_available, aod_status_text


class AodStatusTests(unittest.TestCase):
    def test_detects_registered_wmi_driver(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bus/wmi/drivers/amd-aod").mkdir(parents=True)
            self.assertTrue(aod_driver_available(root))

    def test_missing_driver_explains_unavailability(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(aod_driver_available(Path(directory)))
        self.assertIn("unavailable", aod_status_text(False))


if __name__ == "__main__":
    unittest.main()
