import json
import tempfile
import unittest
from pathlib import Path

from kurisu_voice.backends.speech_cpp import normalize_sref_expression
from kurisu_voice.standard_voices import StandardVoiceRegistry
from kurisu_voice.voices import VoiceRegistry


class VoiceRegistryTests(unittest.TestCase):
    def test_disabled_auto_voices_are_hidden_but_config_voice_remains(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "voice_refs").mkdir()
            (root / "voice_refs" / "hidden.wav").write_bytes(b"hidden")
            (root / "voice_refs" / "visible.wav").write_bytes(b"visible")
            (root / "irodori_embed_profiles").mkdir()
            (root / "irodori_embed_profiles" / "embed.speaker.safetensors").write_bytes(b"embed")
            config = root / "config" / "voices.json"
            config.parent.mkdir()
            config.write_text(json.dumps({
                "version": 1,
                "disabled_auto_voices": ["hidden", "embed"],
                "voices": [{"id": "hidden", "name": "Manual hidden", "reference_wav": "voice_refs/hidden.wav"}],
            }), encoding="utf-8")

            voices = {voice["id"]: voice for voice in VoiceRegistry(root, config).list()}

            self.assertEqual(set(voices), {"hidden", "visible"})
            self.assertEqual(voices["hidden"]["source"], "config")
            self.assertEqual(voices["visible"]["source"], "auto")

    def test_sref_voices_normalize_and_respect_engine_support(self):
        self.assertEqual(normalize_sref_expression("12345"), "sref:12345")
        self.assertEqual(normalize_sref_expression("sref:100:0.6, 200:0.4?t=0.8"), "sref:100:0.6,200:0.4?t=0.8")
        with self.assertRaises(ValueError):
            normalize_sref_expression("../invalid")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config" / "voices.json"
            config.parent.mkdir()
            config.write_text(json.dumps({
                "version": 1,
                "voices": [
                    {"id": "seed1", "name": "Seed One", "sref": "12345"},
                    {"id": "blend1", "name": "Blend", "sref": "sref:100:0.5,200:0.5?t=0.7"},
                ],
            }), encoding="utf-8")

            v5_list = {v["id"]: v for v in StandardVoiceRegistry(root, config).list(engine_name="v5_sref")}
            v3_list = {v["id"]: v for v in StandardVoiceRegistry(root, config).list(engine_name="standard")}
            self.assertTrue(v5_list["seed1"]["fileExists"])
            self.assertTrue(v5_list["seed1"]["tts_supported"])
            self.assertFalse(v3_list["seed1"]["tts_supported"])
            self.assertEqual(v5_list["blend1"]["reference"], "sref:100:0.5,200:0.5?t=0.7")


if __name__ == "__main__":
    unittest.main()
