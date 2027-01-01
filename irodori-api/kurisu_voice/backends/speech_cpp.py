import hashlib
import io
import math
import re
import shutil
import struct
import subprocess
import threading
import uuid
import wave
from pathlib import Path

import numpy as np
import requests
import soundfile as sf

from .base import TTSBackend

SREF_MAX_WAV_BYTES = 25 * 1024 * 1024
SREF_V5_MAX_WAV_SECONDS = 120.0
VALID_CODEC_DECODERS = ("w384-48k", "w768-48k", "original")
VALID_CODEC_DECODER_SETTINGS = ("auto", "w384-48k", "w768-48k", "original")
VOICE_CAPTION_MAX_CHARS = 1000
KNOWN_V5_TAGS = frozenset({
    "whisper", "whispering", "laugh", "laughing", "chuckle", "giggle",
    "sigh", "sighing", "gasp", "gasping", "cry", "crying", "sob",
    "shout", "shouting", "scream", "yell", "groan", "moan",
    "pant", "panting", "cough", "sneeze", "yawn", "snore",
    "hum", "sing", "murmur", "mutter", "breath",
    "happy", "sad", "angry", "excited", "fear", "surprise",
    "neutral", "calm", "nervous", "shy", "tired", "bored", "sleepy",
    "smile", "pause",
})
_HTML_LIKE_TAG_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9_:-]*)(?:\s+[^<>]*)?\s*/?>")
_CLOSING_MARKS = frozenset("」』）】【)］｝\"'”’〕〉》]")
_JP_SENTENCE_ENDERS = frozenset("。｡！？．")
_ASCII_SENTENCE_ENDERS = frozenset(".!?")
_UNSUPPORTED_VOICE_STABLE_URLS = set()
_UNSUPPORTED_VOICE_STABLE_LOCK = threading.Lock()


def normalize_voice_caption(value):
    raw = str(value or "")
    if "\x00" in raw:
        raise ValueError("Voice Caption に不正な制御文字が含まれています。")
    cleaned = re.sub(r"[\r\n\t]+", " ", raw).strip()
    if not cleaned:
        raise ValueError("Voice Caption を入力してください。")
    if len(cleaned) > VOICE_CAPTION_MAX_CHARS:
        raise ValueError(f"Voice Caption は{VOICE_CAPTION_MAX_CHARS}文字以内で入力してください。")
    return cleaned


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
_PDD_REF_CLEAN_LOCK = threading.Lock()
_PDD_REF_CLEAN_CACHE = {}


def sanitize_pdd_text(text):
    """Strip HTML/XML-like markup while keeping inequalities (e.g. a < b) and known v5 tags."""
    raw = str(text or "")
    if not raw:
        return ""

    def _replace(match):
        tag_name = match.group(1).lower()
        return match.group(0) if tag_name in KNOWN_V5_TAGS else ""

    cleaned = _HTML_LIKE_TAG_RE.sub(_replace, raw)
    cleaned = re.sub(r"[ \t\u3000]+", " ", cleaned)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    return cleaned.strip()


def has_v5_scope_tags(text):
    """Return True if text contains a known Irodori v5 tag such as <whisper>...</whisper>."""
    for match in _HTML_LIKE_TAG_RE.finditer(str(text or "")):
        if match.group(1).lower() in KNOWN_V5_TAGS:
            return True
    return False


def split_japanese_sentences(text):
    """Split Japanese/mixed text into sentence pieces while keeping closing quotes attached."""
    raw = str(text or "").strip()
    if not raw:
        return []
    pieces = []
    n = len(raw)
    start = 0
    i = 0
    while i < n:
        ch = raw[i]
        end = 0
        if ch in ("\r", "\n"):
            end = i + 1
        elif ch in _JP_SENTENCE_ENDERS or ch in _ASCII_SENTENCE_ENDERS:
            anywhere = False
            j = i
            while j < n:
                d = raw[j]
                if d in _JP_SENTENCE_ENDERS:
                    anywhere = True
                    j += 1
                elif d in _ASCII_SENTENCE_ENDERS or d in _CLOSING_MARKS:
                    j += 1
                else:
                    break
            if anywhere or j == n or raw[j].isspace():
                end = j
            else:
                i = j
                continue
        if end > 0:
            seg = raw[start:end].strip()
            if seg:
                pieces.append(seg)
            start = end
            i = end
        else:
            i += 1
    tail = raw[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces if pieces else [raw]


def _detect_speech_windows(mono, sr, threshold_db, win_sec=0.02):
    win_samples = max(1, int(round(sr * win_sec)))
    num_wins = max(1, (len(mono) + win_samples - 1) // win_samples)
    thresh_amp = float(10.0 ** (float(threshold_db) / 20.0))
    is_speech = np.zeros(num_wins, dtype=bool)
    for w in range(num_wins):
        seg = mono[w * win_samples:(w + 1) * win_samples]
        if seg.size == 0:
            continue
        if float(np.sqrt(np.mean(np.square(seg)))) >= thresh_amp:
            is_speech[w] = True
    return is_speech, win_samples


def _apply_edge_fade(chunk, fade_samples, fade_in, fade_out):
    if chunk.shape[0] == 0 or fade_samples <= 0:
        return chunk
    out = chunk.copy()
    n = min(fade_samples, out.shape[0])
    if fade_in and n > 1:
        out[:n] *= np.linspace(0.0, 1.0, n, dtype=np.float32)[:, None]
    if fade_out and n > 1:
        out[-n:] *= np.linspace(1.0, 0.0, n, dtype=np.float32)[:, None]
    return out


def clean_ref_wav_bytes(
    wav_path,
    *,
    threshold_db=-38.0,
    max_internal_silence_sec=0.50,
    target_internal_silence_sec=0.22,
    edge_pad_sec=0.05,
):
    """Non-destructively trim edge silences and compress long internal silences for PDD ref WAVs."""
    path = Path(wav_path)
    orig_bytes = path.read_bytes()
    data, sr = sf.read(io.BytesIO(orig_bytes), dtype="float32", always_2d=True)
    if sr <= 0 or data.shape[0] == 0:
        return orig_bytes, hashlib.sha256(orig_bytes).hexdigest(), False

    orig_dur = float(data.shape[0]) / float(sr)
    mono = np.mean(data, axis=1)
    is_speech, win_samples = _detect_speech_windows(mono, sr, threshold_db)
    speech_idx = np.where(is_speech)[0]
    if speech_idx.size == 0:
        return orig_bytes, hashlib.sha256(orig_bytes).hexdigest(), False

    first_w = int(speech_idx[0])
    last_w = int(speech_idx[-1])
    pad_samples = max(0, int(round(edge_pad_sec * sr)))
    fade_samples = max(1, int(round(0.010 * sr)))
    max_sil_wins = max(1, int(round(max_internal_silence_sec * sr / win_samples)))
    target_sil_samples = max(0, int(round(target_internal_silence_sec * sr)))

    start_sample = max(0, first_w * win_samples - pad_samples)
    end_sample = min(data.shape[0], (last_w + 1) * win_samples + pad_samples)

    compress_ranges = []
    w = first_w
    while w <= last_w:
        if not is_speech[w]:
            end_w = w
            while end_w <= last_w and not is_speech[end_w]:
                end_w += 1
            if (end_w - w) >= max_sil_wins:
                s0 = max(start_sample, w * win_samples)
                s1 = min(end_sample, end_w * win_samples)
                if s1 > s0:
                    compress_ranges.append((s0, s1))
            w = end_w
        else:
            w += 1

    chunks = []
    cursor = start_sample
    compressed_spans = 0
    edge_sil_pad = min(int(round(0.04 * sr)), target_sil_samples // 2)
    mid_zero_samples = max(0, target_sil_samples - 2 * edge_sil_pad)
    channels = data.shape[1]

    for s0, s1 in compress_ranges:
        if s0 > cursor:
            seg_end = min(end_sample, s0 + edge_sil_pad)
            chunks.append(_apply_edge_fade(
                data[cursor:seg_end],
                fade_samples,
                fade_in=(cursor == start_sample and start_sample > 0),
                fade_out=True,
            ))
            if mid_zero_samples > 0:
                chunks.append(np.zeros((mid_zero_samples, channels), dtype=np.float32))
            compressed_spans += 1
        cursor = max(start_sample, s1 - edge_sil_pad)

    if cursor < end_sample:
        chunks.append(_apply_edge_fade(
            data[cursor:end_sample],
            fade_samples,
            fade_in=(cursor > start_sample or start_sample > 0),
            fade_out=(end_sample < data.shape[0]),
        ))

    if not chunks:
        return orig_bytes, hashlib.sha256(orig_bytes).hexdigest(), False

    cleaned_arr = np.clip(np.concatenate(chunks, axis=0), -1.0, 1.0)
    cleaned_dur = float(cleaned_arr.shape[0]) / float(sr)
    if cleaned_dur < 0.5 or (compressed_spans == 0 and (orig_dur - cleaned_dur) < 0.05):
        return orig_bytes, hashlib.sha256(orig_bytes).hexdigest(), False

    buf = io.BytesIO()
    sf.write(buf, cleaned_arr, sr, subtype="PCM_16", format="WAV")
    cleaned_bytes = buf.getvalue()
    return cleaned_bytes, hashlib.sha256(cleaned_bytes).hexdigest(), True


def join_sentence_wavs(
    wav_chunks,
    *,
    pause_sec=0.22,
    edge_silence_thresh=0.005,
    max_edge_pad_sec=0.04,
):
    """Join per-sentence WAV chunks with edge silence trimming, 10ms fade, and natural pause."""
    if not wav_chunks:
        raise ValueError("No WAV chunks to join.")
    if len(wav_chunks) == 1:
        return wav_chunks[0]

    decoded = []
    target_sr = 0
    target_ch = 1
    for idx, raw in enumerate(wav_chunks):
        data, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
        if idx == 0:
            target_sr = int(sr) if sr > 0 else 48000
            target_ch = int(data.shape[1]) if data.shape[1] > 0 else 1
        elif data.shape[1] != target_ch:
            if target_ch == 1:
                data = np.mean(data, axis=1, keepdims=True, dtype=np.float32)
            elif data.shape[1] == 1:
                data = np.repeat(data, target_ch, axis=1)
            else:
                data = data[:, :target_ch]
        decoded.append(data)

    pad_samples = max(0, int(round(max_edge_pad_sec * target_sr)))
    fade_samples = max(1, int(round(0.010 * target_sr)))
    pause_samples = max(0, int(round(max(0.0, float(pause_sec)) * target_sr)))
    pause_chunk = np.zeros((pause_samples, target_ch), dtype=np.float32) if pause_samples > 0 else None

    out_parts = []
    num_chunks = len(decoded)
    for idx, chunk in enumerate(decoded):
        mono_abs = np.max(np.abs(chunk), axis=1)
        nz = np.where(mono_abs >= edge_silence_thresh)[0]
        s0 = 0
        s1 = chunk.shape[0]
        trim_start = idx > 0
        trim_end = idx + 1 < num_chunks
        if nz.size > 0:
            if trim_start:
                s0 = max(0, int(nz[0]) - pad_samples)
            if trim_end:
                s1 = min(chunk.shape[0], int(nz[-1]) + 1 + pad_samples)
        trimmed = chunk[s0:s1]
        if trimmed.shape[0] == 0:
            trimmed = chunk
        trimmed = _apply_edge_fade(
            trimmed,
            fade_samples,
            fade_in=(trim_start and s0 > 0),
            fade_out=(trim_end and s1 < chunk.shape[0]),
        )
        if idx > 0 and pause_chunk is not None:
            out_parts.append(pause_chunk)
        out_parts.append(trimmed)

    merged = np.clip(np.concatenate(out_parts, axis=0), -1.0, 1.0)
    buf = io.BytesIO()
    sf.write(buf, merged, target_sr, subtype="PCM_16", format="WAV")
    return buf.getvalue()


def apply_peak_headroom(wav_bytes, *, max_peak_db=-1.0):
    """Proportionally attenuate WAV only when its peak exceeds max_peak_db."""
    if max_peak_db is None:
        return wav_bytes
    info = sf.info(io.BytesIO(wav_bytes))
    data, sr = sf.read(io.BytesIO(wav_bytes), dtype="float32", always_2d=True)
    if data.size == 0 or sr <= 0:
        return wav_bytes
    peak = float(np.max(np.abs(data)))
    limit = float(10.0 ** (float(max_peak_db) / 20.0))
    if peak <= limit or peak <= 1e-9:
        return wav_bytes
    scaled = np.clip(data * (limit / peak), -1.0, 1.0)
    subtype = info.subtype if info.subtype in {"PCM_16", "PCM_24", "PCM_32", "FLOAT"} else "PCM_16"
    buf = io.BytesIO()
    sf.write(buf, scaled, sr, subtype=subtype, format="WAV")
    return buf.getvalue()


class SpeechCppBackend(TTSBackend):
    """Irodori-TTS v5-Sref / v5-PDD backend communicating with `speech.exe serve`."""

    def __init__(
        self,
        url="http://127.0.0.1:18092/v1/audio/speech",
        speech_bin="",
        model_path="",
        *,
        mode="v5_sref",
        codec_decoder=None,
        voice_stable=False,
        duration_scale=1.05,
        num_steps=40,
        seed=None,
        timeout=300,
        cache_dir=None,
        request_options=None,
        auto_split_multi_sentence=None,
        auto_clean_ref_wav=None,
        sentence_pause_sec=0.22,
        peak_headroom_db=-1.0,
    ):
        self.mode = str(mode or "v5_sref").strip().lower()
        if self.mode not in ("v5_sref", "v5_pdd"):
            raise ValueError(f"Unsupported SpeechCppBackend mode: {self.mode}")
        if self.mode == "v5_pdd":
            decoder = str(codec_decoder or "w768-48k").strip()
            if decoder not in VALID_CODEC_DECODERS:
                raise ValueError(f"未対応の codec_decoder です: {decoder}（対応: {', '.join(VALID_CODEC_DECODERS)}）")
            self.codec_decoder = decoder
            self.auto_split_multi_sentence = True if auto_split_multi_sentence is None else bool(auto_split_multi_sentence)
            self.auto_clean_ref_wav = True if auto_clean_ref_wav is None else bool(auto_clean_ref_wav)
            self.sentence_pause_sec = max(0.0, float(sentence_pause_sec))
            self.peak_headroom_db = float(peak_headroom_db) if peak_headroom_db is not None else None
        else:
            self.codec_decoder = None
            self.auto_split_multi_sentence = False if auto_split_multi_sentence is None else bool(auto_split_multi_sentence)
            self.auto_clean_ref_wav = False if auto_clean_ref_wav is None else bool(auto_clean_ref_wav)
            self.sentence_pause_sec = max(0.0, float(sentence_pause_sec))
            self.peak_headroom_db = None
        self.url = str(url).rstrip("/")
        self.base_url = self.url.split("/v1/", 1)[0].rstrip("/")
        self.speech_bin = Path(speech_bin).expanduser() if speech_bin else None
        self.model_path = Path(model_path).expanduser() if model_path else None
        self.voice_stable = bool(voice_stable) if self.mode == "v5_sref" else False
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
        if self.mode == "v5_pdd" and self.auto_clean_ref_wav:
            st = path.stat()
            cache_key = (str(path), int(st.st_mtime_ns), int(st.st_size))
            with _PDD_REF_CLEAN_LOCK:
                cached = _PDD_REF_CLEAN_CACHE.get(cache_key)
                if cached is None:
                    upload_bytes, digest, _ = clean_ref_wav_bytes(path)
                    if len(_PDD_REF_CLEAN_CACHE) >= 64:
                        _PDD_REF_CLEAN_CACHE.clear()
                    _PDD_REF_CLEAN_CACHE[cache_key] = (upload_bytes, digest)
                else:
                    upload_bytes, digest = cached
            voice_name = f"ref_cln_{digest[:16]}"
        else:
            upload_bytes = wav_bytes
            digest = hashlib.sha256(wav_bytes).hexdigest()
            voice_name = f"ref_{digest[:16]}"
        with self._lock:
            if voice_name in self._registered_voices:
                return voice_name
        self._upload_voice(voice_name, path.name, upload_bytes, "audio/wav", "リファレンスWAV")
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
        cache_prefix = "v5_pdd" if self.mode == "v5_pdd" else "v5_sref"
        cache_path = cache_dir / f"{cache_prefix}_{self._model_fingerprint()}_{embed_sha[:24]}.voice.gguf"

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
        voice_caption = options.get("voice_caption")
        speaker_embedding_path = str(options.get("speaker_embedding_path") or "")
        if voice_caption and (sref or voice_ref or speaker_embedding_path):
            raise ValueError("Voice Caption cannot be combined with sref, reference WAV, or speaker embedding")
        if self.mode == "v5_pdd":
            if sref:
                raise ValueError("sref 指定は v5-sref エンジン専用です。PDD エンジンでは使用できません。")
            if voice_caption:
                return "none", "voice_caption"
            if voice_ref and speaker_embedding_path:
                raise ValueError("reference WAV and speaker embedding cannot be used together")
            if speaker_embedding_path:
                return self._ensure_speaker_embed_registered(speaker_embedding_path), "speaker_embedding"
            if voice_ref:
                return self._ensure_wav_registered(voice_ref), "reference_wav"
            raise ValueError("v5-pdd 用の Voice（Voice Caption / 参照WAV / Speaker Embedding）が指定されていません。")
        if voice_caption:
            raise ValueError("Voice Caption は v5-pdd4 / v5-pdd2 エンジン専用です。")
        if sref:
            return normalize_sref_expression(sref), "sref"
        if voice_ref and speaker_embedding_path:
            raise ValueError("reference WAV and speaker embedding cannot be used together")
        if speaker_embedding_path:
            return self._ensure_speaker_embed_registered(speaker_embedding_path), "speaker_embedding"
        if voice_ref:
            return self._ensure_wav_registered(voice_ref), "reference_wav"
        raise ValueError("v5-sref 用の Voice（sref / 参照WAV / Speaker Embedding）が指定されていません。")

    def _send_speech_request(self, build_payload, voice_ref, options):
        for attempt in range(3):
            resolved_voice, kind = self._resolve_voice(voice_ref, options)
            payload = build_payload(resolved_voice, kind)
            response = requests.post(self.url, json=payload, timeout=self.timeout)
            if not response.ok:
                detail = response.text
                try:
                    detail = response.json().get("error", {}).get("message") or detail
                except Exception:
                    pass
                lower = detail.lower()
                if response.status_code == 400 and "voice_stable" in payload and "unrecognized" in lower and "voice_stable" in lower:
                    with _UNSUPPORTED_VOICE_STABLE_LOCK:
                        _UNSUPPORTED_VOICE_STABLE_URLS.add(self.url)
                    continue
                if attempt == 0 and kind not in ("sref", "voice_caption") and response.status_code in (400, 404) and (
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
            return response

        raise RuntimeError("speech.cpp への音声合成に失敗しました。")

    def _resolve_pdd_decoder(self, options):
        raw = str(options.get("codec_decoder") or "").strip()
        if not raw or raw.lower() == "auto":
            return self.codec_decoder
        if raw not in VALID_CODEC_DECODERS:
            raise ValueError(f"未対応の codec_decoder です: {raw}（対応: {', '.join(VALID_CODEC_DECODERS)}）")
        return raw

    def synthesize_chunk(self, text, voice_ref="", options=None):
        options = dict(options or {})
        duration_scale = float(options.get("duration_scale", self.duration_scale))
        seed = options.get("seed", self.seed)

        if self.mode == "v5_pdd":
            decoder = self._resolve_pdd_decoder(options)
            raw_text = str(text)
            cleaned_text = sanitize_pdd_text(raw_text) or raw_text.strip()
            pieces = (
                split_japanese_sentences(cleaned_text)
                if (self.auto_split_multi_sentence and not has_v5_scope_tags(cleaned_text))
                else [cleaned_text]
            )
            pieces = [p for p in pieces if p and p.strip()] or [cleaned_text]
            piece_wavs = []
            effective_seed = int(seed) if seed is not None else None

            for idx, piece in enumerate(pieces):
                def _build_pdd(resolved_voice, kind, piece_text=piece, cur_seed=effective_seed):
                    payload = {
                        "input": piece_text,
                        "voice": resolved_voice,
                        "response_format": "wav",
                        "duration_scale": duration_scale,
                        "codec_decoder": decoder,
                    }
                    if kind == "voice_caption":
                        payload["voice_caption"] = normalize_voice_caption(options.get("voice_caption"))
                    if cur_seed is not None:
                        payload["seed"] = int(cur_seed)
                    if "keep_tail" in options and options["keep_tail"] is not None:
                        payload["keep_tail"] = bool(options["keep_tail"])
                    elif "keep_tail" in self.request_options and self.request_options["keep_tail"] is not None:
                        payload["keep_tail"] = bool(self.request_options["keep_tail"])
                    return payload

                response = self._send_speech_request(_build_pdd, voice_ref, options)
                piece_wavs.append(response.content)
                if idx == 0 and effective_seed is None:
                    resp_seed = response.headers.get("X-Speech-Seed")
                    if resp_seed:
                        try:
                            effective_seed = int(resp_seed)
                        except ValueError:
                            pass

            merged = join_sentence_wavs(piece_wavs, pause_sec=self.sentence_pause_sec) if len(piece_wavs) > 1 else piece_wavs[0]
            return apply_peak_headroom(merged, max_peak_db=self.peak_headroom_db)

        voice_stable = bool(options.get("voice_stable", self.voice_stable))
        num_steps = int(options.get("num_steps", self.num_steps))

        def _build_sref(resolved_voice, _kind):
            with _UNSUPPORTED_VOICE_STABLE_LOCK:
                send_voice_stable = self.url not in _UNSUPPORTED_VOICE_STABLE_URLS
            payload = {
                "input": str(text),
                "voice": resolved_voice,
                "response_format": "wav",
                "duration_scale": duration_scale,
                "steps": num_steps,
            }
            if send_voice_stable:
                payload["voice_stable"] = voice_stable
            if seed is not None:
                payload["seed"] = int(seed)
            for key in ("cfg_scale_text", "cfg_scale_speaker", "cfg_scale_tag", "keep_tail"):
                if key in self.request_options and key not in payload:
                    payload[key] = self.request_options[key]
                if key in options:
                    payload[key] = options[key]
            return payload

        return self._send_speech_request(_build_sref, voice_ref, options).content

    def capabilities(self):
        is_pdd = self.mode == "v5_pdd"
        return {
            "backend": "speech.cpp",
            "mode": self.mode,
            "supports_reference_wav": True,
            "supports_speaker_embedding": True,
            "supports_sref": not is_pdd,
            "supports_voice_caption": is_pdd,
            "codec_decoder": self.codec_decoder,
            "supports_plain_safetensors": False,
            "max_text_chars": 240,
        }
