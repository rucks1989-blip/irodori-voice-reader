import json
import re
from pathlib import Path

from .backends.speech_cpp import normalize_sref_expression, normalize_voice_caption

V5_SREF_ENGINES = {"v5_sref", "v5_sref_stable"}
V5_PDD_ENGINES = {"v5_pdd4_gpu", "v5_pdd4_cpu", "v5_pdd2_gpu", "v5_pdd2_cpu"}


def _slug(value):
    value = re.sub(r"\.speaker$", "", str(value or ""), flags=re.I)
    value = re.sub(r"[^0-9A-Za-z_\-\u3040-\u30ff\u3400-\u9fff]+", "-", value).strip("-")
    return value.casefold() or "voice"


class VoiceRegistry:
    def __init__(self, root, config_path=None):
        self.root = Path(root).resolve()
        self.config_path = Path(config_path or self.root / "config" / "voices.json")
        self._voices = {}
        self.reload()

    def _resolve(self, value):
        path = Path(str(value or "")).expanduser()
        return (self.root / path).resolve() if not path.is_absolute() else path.resolve()

    def _add(self, voice_id, name, kind, path, source="auto"):
        path = self._resolve(path)
        if not path.is_file():
            return
        voice_id = _slug(voice_id or path.stem)
        if voice_id in self._voices:
            return
        reference = str(path.relative_to(self.root)) if path.is_relative_to(self.root) else str(path)
        self._voices[voice_id] = {
            "id": voice_id,
            "name": str(name or path.stem).replace(".speaker", ""),
            "type": kind,
            "reference": reference.replace("\\", "/"),
            "path": str(path),
            "source": source,
        }

    def _add_sref(self, voice_id, name, sref_value, source="config"):
        try:
            normalized = normalize_sref_expression(sref_value)
        except ValueError:
            return
        voice_id = _slug(voice_id)
        if not voice_id or voice_id in self._voices:
            return
        self._voices[voice_id] = {
            "id": voice_id,
            "name": str(name or voice_id),
            "type": "sref",
            "reference": normalized,
            "sref": normalized,
            "path": "",
            "source": source,
        }

    def _add_voice_caption(self, voice_id, name, caption_value, source="config"):
        try:
            normalized = normalize_voice_caption(caption_value)
        except ValueError:
            return
        voice_id = _slug(voice_id)
        if not voice_id or voice_id in self._voices:
            return
        self._voices[voice_id] = {
            "id": voice_id,
            "name": str(name or voice_id),
            "type": "voice_caption",
            "reference": normalized,
            "voice_caption": normalized,
            "path": "",
            "source": source,
        }

    def reload(self):
        self._voices = {}
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
        except Exception:
            raw = {}
        disabled_values = raw.get("disabled_auto_voices", []) if isinstance(raw, dict) else []
        if not isinstance(disabled_values, list):
            disabled_values = []
        disabled_auto_voices = {_slug(item) for item in disabled_values if isinstance(item, (str, int)) and str(item).strip()}
        for item in raw.get("voices", []) if isinstance(raw, dict) else []:
            if not isinstance(item, dict) or item.get("enabled", True) is False:
                continue
            if item.get("sref"):
                self._add_sref(item.get("id"), item.get("name"), item["sref"], "config")
            elif item.get("voice_caption"):
                self._add_voice_caption(item.get("id"), item.get("name"), item["voice_caption"], "config")
            elif item.get("speaker_embedding"):
                self._add(item.get("id"), item.get("name"), "speaker_embedding", item["speaker_embedding"], "config")
            elif item.get("reference_wav"):
                self._add(item.get("id"), item.get("name"), "reference_wav", item["reference_wav"], "config")
            elif item.get("safetensors"):
                self._add(item.get("id"), item.get("name"), "safetensors", item["safetensors"], "config")
        for folder in (self.root / "voice_refs", self.root / "speaker_voice_refs"):
            if folder.is_dir():
                for path in sorted(folder.rglob("*.wav")):
                    if _slug(path.stem) in disabled_auto_voices:
                        continue
                    self._add(path.stem, path.stem, "reference_wav", path)
        embedding_dir = self.root / "irodori_embed_profiles"
        if embedding_dir.is_dir():
            for path in sorted(embedding_dir.glob("*.speaker.safetensors")):
                voice_id = path.name.removesuffix(".speaker.safetensors")
                if _slug(voice_id) in disabled_auto_voices:
                    continue
                self._add(voice_id, voice_id, "speaker_embedding", path)

    @staticmethod
    def _is_tts_supported(kind, engine_name=None):
        if kind == "safetensors":
            return False
        if kind == "sref":
            if engine_name is None:
                return True
            return engine_name in V5_SREF_ENGINES
        if kind == "voice_caption":
            if engine_name is None:
                return True
            return engine_name in V5_PDD_ENGINES
        return True

    def list(self, engine_name=None):
        self.reload()
        items = []
        for item in self._voices.values():
            entry = {
                **{key: value for key, value in item.items() if key != "path"},
                "tts_supported": self._is_tts_supported(item["type"], engine_name),
            }
            if item["type"] == "sref":
                entry["fileExists"] = True
                entry["engine_only"] = "v5_sref"
            elif item["type"] == "voice_caption":
                entry["fileExists"] = True
                entry["engine_only"] = "v5_pdd"
            items.append(entry)
        return items

    def get(self, voice_id):
        self.reload()
        voice_id = _slug(voice_id)
        if voice_id not in self._voices:
            raise KeyError(f"voiceが見つかりません: {voice_id}")
        return dict(self._voices[voice_id])
