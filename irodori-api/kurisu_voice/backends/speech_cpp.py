import hashlib
import io
import shutil
import struct
import subprocess
import threading
import uuid
import wave
from pathlib import Path

import requests

from .base import TTSBackend

SREF_MAX_WAV_BYTES = 25 * 1024 * 1024
SREF_V5_MAX_WAV_SECONDS = 120.0


def normalize_sref_expression(value):
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("sref シードまたはブレンドを指定してください（例: sref:12345）。")
    if any(ch in raw for ch in ("\r", "\n", "\t", "\x00")):
        raise ValueError("sref 指定に不正な文字が含まれています。")
    body = raw[5:].strip() if raw.casefold().startswith("sref:") else raw
    body = ",".join(part.strip() for part in body.split(",") if part.strip()) if "," in body else body.strip()
    # Allow single seed: sref:12345
    # Or blend: sref:100:0.6,200:0.4 or sref:100:0.6,200:0.4?t=0.8
    import re
    single_ok = re.fullmatch(r"\d{1,19}", body) is not None
    blend_ok = re.fullmatch(
        r"\d{1,19}:[0-9]+(?:\.[0-9]+)?(?:,\d{1,19}:[0-9]+(?:\.[0-9]+)?)*(?:\?t=[0-9]+(?:\.[0-9]+)?)?",
        body,
    ) is not None
    if not (single_ok or blend_ok):
        raise ValueError(
            "sref の形式が不正です。単一シード（例: sref:12345）またはブレンド式（例: sref:100:0.6,200:0.4?t=0.8）を指定してください。"
        )
    return f"sref:{body}"


def _wav_duration_seconds(wav_bytes):
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise ValueError("正常なWAVファイルではありません。")
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            if rate > 0:
                return float(frames) / float(rate)
    except wave.Error:
        pass
    # Fallback RIFF/fmt/data chunk scan for IEEE float (format=3) or extensible WAVs
    pos = 12
    byte_rate = 0
    data_size = 0
    while pos + 8 <= len(wav_bytes):
        chunk_id = wav_bytes[pos:pos + 4]
        chunk_size = struct.unpack_from("<I", wav_bytes, pos + 4)[0]
        chunk_start = pos + 8
        if chunk_id == b"fmt " and chunk_size >= 16 and chunk_start + 16 <= len(wav_bytes):
            byte_rate = struct.unpack_from("<I", wav_bytes, chunk_start + 8)[0]
        elif chunk_id == b"data":
            data_size = chunk_size
            break
        pos = chunk_start + chunk_size + (chunk_size & 1)
    if byte_rate > 0 and data_size > 0:
        return float(data_size) / float(byte_rate)
    raise ValueError("WAVファイルの長さを判定できません。")


_SHARED_CACHE_LOCK = threading.Lock()
_SHARED_REGISTERED_VOICES = {}


class SpeechCppBackend(TTSBackend):
    """Irodori-TTS v5-Sref backend communicating with `speech.exe serve`."""

    def __init__(
        self,
        url="http://127.0.0.1:18092/v1/audio/speech",
        speech_bin="",
        model_path="",
        *,
        voice_stable=False,
        duration_scale=1.05,
        num_steps=40,
        seed=None,
        timeout=300,
        cache_dir=None,
        request_options=None,
    ):
        self.url = str(url).rstrip("/")
        self.base_url = self.url.split("/v1/", 1)[0].rstrip("/")
        self.speech_bin = Path(speech_bin).expanduser() if speech_bin else None
        self.model_path = Path(model_path).expanduser() if model_path else None
        self.voice_stable = bool(voice_stable)
        self.duration_scale = float(duration_scale)
        self.num_steps = int(num_steps)
        self.seed = int(seed) if seed is not None else None
        self.timeout = timeout
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None
        self.request_options = dict(request_options or {})
        self._lock = threading.Lock()
        with _SHARED_CACHE_LOCK:
            self._registered_voices = _SHARED_REGISTERED_VOICES.setdefault(self.base_url, set())

    def health(self):
        try:
            response = requests.get(f"{self.base_url}/health", timeout=3)
            return response.ok
        except requests.RequestException:
            return False

    def clear_registered_voices(self):
        with self._lock:
            self._registered_voices.clear()

    def _model_fingerprint(self):
        if self.model_path and self.model_path.is_file():
            st = self.model_path.stat()
            raw = f"{self.model_path.name}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8")
            return hashlib.sha256(raw).hexdigest()[:12]
        return "default"

    def _voice_cache_dir(self):
        directory = self.cache_dir or (Path.cwd() / "cache" / "voice_gguf")
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _ensure_wav_registered(self, wav_path):
        path = Path(wav_path).resolve()
        if not path.is_file():
            raise ValueError(f"参照WAVが見つかりません: {wav_path}")
        size_bytes = path.stat().st_size
        if size_bytes <= 0 or size_bytes > SREF_MAX_WAV_BYTES:
            raise ValueError("参照WAVサイズが speech.cpp の上限（25MB）を超えています。")
        wav_bytes = path.read_bytes()
        duration = _wav_duration_seconds(wav_bytes)
        if duration <= 0:
            raise ValueError("WAVファイルに有効な音声データが含まれていません。")
        if duration > SREF_V5_MAX_WAV_SECONDS:
            raise ValueError(
                f"WAVの長さ（{duration:.1f}秒）が v5-sref の上限（{int(SREF_V5_MAX_WAV_SECONDS)}秒）を超えています。"
            )
        digest = hashlib.sha256(wav_bytes).hexdigest()
        voice_name = f"ref_{digest[:16]}"
        with self._lock:
            if voice_name in self._registered_voices:
                return voice_name
        self._upload_voice(voice_name, path.name, wav_bytes, "audio/wav", "リファレンスWAV")
        return voice_name

    def _convert_speaker_embed(self, embed_path):
        src = Path(embed_path).resolve()
        if not src.is_file():
            raise ValueError(f"Speaker Embeddingが見つかりません: {embed_path}")
        if not self.speech_bin or not self.speech_bin.is_file():
            raise RuntimeError(f"speech.exe が見つかりません: {self.speech_bin}")
        if not self.model_path or not self.model_path.is_file():
            raise RuntimeError(f"v5-sref モデルが見つかりません: {self.model_path}")

        embed_bytes = src.read_bytes()
        embed_sha = hashlib.sha256(embed_bytes).hexdigest()
        voice_name = f"emb_{embed_sha[:16]}"
        cache_dir = self._voice_cache_dir()
        cache_path = cache_dir / f"v5_sref_{self._model_fingerprint()}_{embed_sha[:24]}.voice.gguf"

        with self._lock:
            if cache_path.is_file() and cache_path.stat().st_size >= 24:
                cached = cache_path.read_bytes()
                if cached[:4] == b"GGUF":
                    return voice_name, cached, f"{src.stem}.voice.gguf"
                cache_path.unlink(missing_ok=True)

            staged_input = None
            tmp_out = cache_dir / f".{cache_path.stem}.{uuid.uuid4().hex[:8]}.tmp.gguf"
            try:
                input_for_cli = src
                if not src.name.lower().endswith(".speaker.safetensors"):
                    staged_input = cache_dir / f".stage_{uuid.uuid4().hex[:10]}.speaker.safetensors"
                    shutil.copy2(src, staged_input)
                    input_for_cli = staged_input
                cmd = [
                    str(self.speech_bin),
                    "voice",
                    str(self.model_path),
                    str(input_for_cli),
                    str(tmp_out),
                    "--device",
                    "cpu",
                ]
                creationflags = 0x08000000  # CREATE_NO_WINDOW
                res = subprocess.run(
                    cmd,
                    cwd=str(self.speech_bin.parent),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    creationflags=creationflags,
                    check=False,
                )
                if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size < 24:
                    detail = (res.stderr or res.stdout or f"exit={res.returncode}").strip()
                    raise ValueError(
                        f"v5-sref 向けの .speaker.safetensors → .voice.gguf 変換に失敗しました: {detail}"
                    )
                gguf_bytes = tmp_out.read_bytes()
                if gguf_bytes[:4] != b"GGUF":
                    raise ValueError("変換後の .voice.gguf が有効な GGUF 形式ではありません。")
                tmp_out.replace(cache_path)
                return voice_name, gguf_bytes, f"{src.stem}.voice.gguf"
            finally:
                tmp_out.unlink(missing_ok=True)
                if staged_input is not None:
                    staged_input.unlink(missing_ok=True)

    def _ensure_speaker_embed_registered(self, embed_path):
        src = Path(embed_path).resolve()
        if not src.is_file():
            raise ValueError(f"Speaker Embeddingが見つかりません: {embed_path}")
        embed_sha = hashlib.sha256(src.read_bytes()).hexdigest()
        voice_name = f"emb_{embed_sha[:16]}"
        with self._lock:
            if voice_name in self._registered_voices:
                return voice_name
        voice_name, gguf_bytes, filename = self._convert_speaker_embed(src)
        self._upload_voice(voice_name, filename, gguf_bytes, "application/octet-stream", "Speaker Embedding")
        return voice_name

    def _upload_voice(self, voice_name, filename, content_bytes, mime_type, label):
        response = requests.post(
            f"{self.base_url}/speech/voices",
            data={"task": "synthesis", "name": voice_name},
            files={"file": (filename, content_bytes, mime_type)},
            timeout=60,
        )
        if not response.ok:
            detail = response.text
            try:
                detail = response.json().get("error", {}).get("message") or detail
            except Exception:
                pass
            if "already a voice" in detail.lower():
                with self._lock:
                    self._registered_voices.add(voice_name)
                return
            if response.status_code < 500:
                raise ValueError(f"speech.cpp への{label}登録に失敗しました: {detail}")
            raise RuntimeError(f"speech.cpp error {response.status_code}: {detail[:500]}")
        with self._lock:
            self._registered_voices.add(voice_name)

    def _resolve_voice(self, voice_ref, options):
        sref = options.get("sref")
        speaker_embedding_path = str(options.get("speaker_embedding_path") or "")
        if sref:
            return normalize_sref_expression(sref), "sref"
        if voice_ref and speaker_embedding_path:
            raise ValueError("reference WAV and speaker embedding cannot be used together")
        if speaker_embedding_path:
            return self._ensure_speaker_embed_registered(speaker_embedding_path), "speaker_embedding"
        if voice_ref:
            return self._ensure_wav_registered(voice_ref), "reference_wav"
        raise ValueError("v5-sref 用の Voice（sref / 参照WAV / Speaker Embedding）が指定されていません。")

    def synthesize_chunk(self, text, voice_ref="", options=None):
        options = dict(options or {})
        voice_stable = bool(options.get("voice_stable", self.voice_stable))
        duration_scale = float(options.get("duration_scale", self.duration_scale))
        num_steps = int(options.get("num_steps", self.num_steps))
        seed = options.get("seed", self.seed)

        for attempt in range(2):
            resolved_voice, kind = self._resolve_voice(voice_ref, options)
            payload = {
                "input": str(text),
                "voice": resolved_voice,
                "response_format": "wav",
                "duration_scale": duration_scale,
                "steps": num_steps,
                "voice_stable": voice_stable,
            }
            if seed is not None:
                payload["seed"] = int(seed)
            for key in ("cfg_scale_text", "cfg_scale_speaker", "cfg_scale_tag", "keep_tail"):
                if key in self.request_options and key not in payload:
                    payload[key] = self.request_options[key]
                if key in options:
                    payload[key] = options[key]

            response = requests.post(self.url, json=payload, timeout=self.timeout)
            if not response.ok:
                detail = response.text
                try:
                    detail = response.json().get("error", {}).get("message") or detail
                except Exception:
                    pass
                lower = detail.lower()
                if attempt == 0 and kind != "sref" and response.status_code in (400, 404) and (
                    "voice" in lower or "not found" in lower or "unknown" in lower
                ):
                    with self._lock:
                        self._registered_voices.discard(resolved_voice)
                    continue
                if 400 <= response.status_code < 500:
                    raise ValueError(f"speech.cpp error ({response.status_code}): {detail[:500]}")
                raise RuntimeError(f"speech.cpp error {response.status_code}: {detail[:500]}")

            if len(response.content) < 44 or response.content[:4] != b"RIFF" or response.content[8:12] != b"WAVE":
                raise RuntimeError("speech.cpp から正常なWAVが返りませんでした。")
            return response.content

        raise RuntimeError("speech.cpp への音声合成に失敗しました。")

    def capabilities(self):
        return {
            "backend": "speech.cpp",
            "supports_reference_wav": True,
            "supports_speaker_embedding": True,
            "supports_sref": True,
            "supports_plain_safetensors": False,
            "max_text_chars": 240,
        }
