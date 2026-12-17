import os
import tempfile
from pathlib import Path

from .audio_join import combine_wavs
from .models import SynthesisResult
from .planner import build_plan


class KurisuVoice:
    def __init__(self, root, profile, backend):
        self.root = Path(root).resolve()
        self.profile = dict(profile)
        self.backend = backend

    def _split_profile(self, text, split_options=None):
        profile = dict(self.profile)
        split_options = dict(split_options or {})
        raw_strategy = str(split_options.get("strategy") or "").strip().lower()
        default_limit = 240 if str(profile.get("split_strategy") or "").startswith("v5") else 120
        if raw_strategy in ("v3", "v5_sref", "v5_pdd", "v5_pdd4", "v5_pdd2", "v5_pdd_gpu", "v5_pdd_cpu"):
            profile["split_strategy"] = "v5_pdd" if raw_strategy.startswith("v5_pdd") else raw_strategy
            if raw_strategy == "v5_pdd_cpu":
                default_limit = 80
            elif raw_strategy.startswith("v5"):
                default_limit = 240
            else:
                default_limit = 120
        if split_options.get("enabled") is False:
            profile["target_chars"] = max(len(str(text)), int(profile.get("target_chars", 250)))
            profile["storyteller_target_chars"] = profile["target_chars"]
            profile["hard_max_chars"] = len(str(text))
        elif split_options:
            base_limit = default_limit if raw_strategy else (profile.get("target_chars") or default_limit)
            character_limit = max(20, min(2000, int(split_options.get("max_chars") or base_limit)))
            profile["target_chars"] = character_limit
            profile["storyteller_target_chars"] = character_limit
            profile["hard_max_chars"] = character_limit
            profile["preserve_dialogue"] = bool(split_options.get("preserve_dialogue", True))
            profile["keep_character_tags_separate"] = bool(split_options.get("keep_character_tags_separate", True))
        return profile

    def plan(self, text, split_options=None, trace=None):
        return build_plan(text, self._split_profile(text, split_options), self.root, trace=trace)

    def synthesize(self, text, options=None, trace=None):
        options = dict(options or {})
        split_options = options.pop("split_options", None)
        # Keep profile/voice-id defaults, but let the API override the
        # reference for this request without changing existing callers.
        direct_voice_ref = str(options.pop("voice_ref_path", "") or "")
        direct_speaker_embedding = str(options.pop("speaker_embedding_path", "") or "")
        direct_sref = str(options.pop("sref", "") or "")
        direct_voice_caption = str(options.pop("voice_caption", "") or "")
        if direct_voice_ref and direct_speaker_embedding:
            raise ValueError("reference WAV and speaker embedding cannot be used together")
        if direct_voice_caption and (direct_voice_ref or direct_speaker_embedding or direct_sref):
            raise ValueError("Voice Caption cannot be combined with sref, reference WAV, or speaker embedding")
        effective_profile = self._split_profile(text, split_options)
        plan = build_plan(text, effective_profile, self.root, trace=trace)
        wav_paths, generated = [], []
        output = None
        try:
            for item in plan:
                if item.get("skip_tts"):
                    continue
                chunk_options = {
                    "text_chunk_size": effective_profile.get("target_chars", 250),
                    "text_chunk_mode": self.profile.get("audio_cpp_text_chunk_mode", "japanese"),
                    **options,
                }
                sref_value = direct_sref or self.profile.get("default_sref") or ""
                caption_value = direct_voice_caption or self.profile.get("default_voice_caption") or ""
                if direct_voice_caption or (caption_value and not direct_voice_ref and not direct_speaker_embedding and not direct_sref):
                    voice_ref = ""
                    chunk_options["voice_caption"] = caption_value
                    chunk_options.pop("speaker_embedding_path", None)
                    chunk_options.pop("sref", None)
                elif sref_value and not direct_voice_ref and not direct_speaker_embedding:
                    voice_ref = ""
                    chunk_options["sref"] = sref_value
                    chunk_options.pop("speaker_embedding_path", None)
                    chunk_options.pop("voice_caption", None)
                else:
                    voice_ref = "" if direct_speaker_embedding else direct_voice_ref or item.get("voice_ref_path") or self.profile.get("default_voice_path") or ""
                    if direct_speaker_embedding:
                        chunk_options["speaker_embedding_path"] = direct_speaker_embedding
                    if not voice_ref and not direct_speaker_embedding:
                        chunk_options.setdefault(
                            "speaker_embedding_path",
                            self.profile.get("default_speaker_embedding_path") or "",
                        )
                wav = self.backend.synthesize_chunk(
                    item["text"],
                    voice_ref,
                    chunk_options,
                )
                fd, path = tempfile.mkstemp(prefix="kurisu_chunk_", suffix=".wav")
                os.close(fd)
                Path(path).write_bytes(wav)
                wav_paths.append(path)
                generated.append(item)
            if not wav_paths:
                raise RuntimeError("読み上げ対象がありません。")
            output = combine_wavs(wav_paths, [item.get("silence_after_ms", 0) for item in generated], self.profile.get("fade_ms", 0))
            return SynthesisResult(Path(output), generated)
        finally:
            for path in wav_paths:
                if str(path) != str(output):
                    Path(path).unlink(missing_ok=True)
