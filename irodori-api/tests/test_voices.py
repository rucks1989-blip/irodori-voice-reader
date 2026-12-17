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

    def test_all_8_engines_tts_supported_matrix(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "voice_refs").mkdir()
            (root / "voice_refs" / "w1.wav").write_bytes(b"RIFF")
            (root / "irodori_embed_profiles").mkdir()
            (root / "irodori_embed_profiles" / "e1.speaker.safetensors").write_bytes(b"emb")
            (root / "plain.safetensors").write_bytes(b"plain")
            config = root / "config" / "voices.json"
            config.parent.mkdir()
            config.write_text(json.dumps({
                "version": 1,
                "voices": [
                    {"id": "s1", "name": "S1", "sref": "sref:12345"},
                    {"id": "c1", "name": "C1", "voice_caption": "落ち着いた女性"},
                    {"id": "p1", "name": "P1", "safetensors": "plain.safetensors"},
                ],
            }), encoding="utf-8")

            engines = (
                "standard", "voice_stable",
                "v5_sref", "v5_sref_stable",
                "v5_pdd4_gpu", "v5_pdd4_cpu",
                "v5_pdd2_gpu", "v5_pdd2_cpu",
            )
            pdd_engines = {"v5_pdd4_gpu", "v5_pdd4_cpu", "v5_pdd2_gpu", "v5_pdd2_cpu"}
            sref_engines = {"v5_sref", "v5_sref_stable"}
            for engine in engines:
                items = {v["id"]: v for v in StandardVoiceRegistry(root, config).list(engine_name=engine)}
                self.assertTrue(items["w1"]["tts_supported"], engine)
                self.assertTrue(items["e1"]["tts_supported"], engine)
                self.assertEqual(items["s1"]["tts_supported"], engine in sref_engines, engine)
                self.assertEqual(items["c1"]["tts_supported"], engine in pdd_engines, engine)
                self.assertFalse(items["p1"]["tts_supported"], engine)
                self.assertTrue(items["c1"]["fileExists"], engine)
                self.assertEqual(items["c1"]["engine_only"], "v5_pdd", engine)


if __name__ == "__main__":
    unittest.main()
