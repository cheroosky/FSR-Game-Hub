import unittest

from profile_settings import apply_profile, read_profile


SAMPLE = (
    "; retained comment\r\n[FrameGen]\r\nEnabled=auto\r\nFGInput=auto\r\nFGOutput=auto\r\n"
    "[FSR]\r\nFsr4Update=auto\r\nFsr4Preset=auto\r\nFsr4EnableWatermark=auto\r\n"
    "[Spoofing]\r\nDxgi=auto\r\nOther=value\r\n"
)


class ProfileSettingsTests(unittest.TestCase):
    def test_fsr_and_frame_gen_choices_preserve_unrelated_lines(self):
        result = apply_profile(SAMPLE, fsr4=True, frame_mode="Experimental FSR FG", watermark=True, dlss_inputs=False)
        self.assertIn("Fsr4Update=true\r\n", result)
        self.assertIn("FGInput=upscaler\r\n", result)
        self.assertIn("FGOutput=fsrfg\r\n", result)
        self.assertIn("Dxgi=false\r\nOther=value\r\n", result)
        self.assertTrue(result.startswith("; retained comment\r\n"))

    def test_missing_setting_fails_without_partial_result(self):
        with self.assertRaises(ValueError):
            apply_profile(SAMPLE.replace("Fsr4Update=auto\r\n", ""), fsr4=True,
                          frame_mode="Off", watermark=False, dlss_inputs=True)

    def test_quality_preset_roundtrip(self):
        result = apply_profile(SAMPLE, fsr4=True, frame_mode="Experimental FSR FG",
                               watermark=True, dlss_inputs=False, fsr_preset="Quality")
        self.assertEqual(read_profile(result), {
            "fsr4": True, "fsr_preset": "Quality", "frame_mode": "Experimental FSR FG",
            "watermark": True, "dlss_inputs": False,
        })


if __name__ == "__main__":
    unittest.main()
