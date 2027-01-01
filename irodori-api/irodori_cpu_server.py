#!/usr/bin/env python3
"""Lightweight local HTTP server wrapping `irodori-cpu.exe worker`.

Provides a `speech.cpp`-compatible HTTP interface (`/health`, `/speech/voices`,
`/v1/audio/speech`, `/shutdown`) for `v5_pdd4_cpu` and `v5_pdd2_cpu`.

On Windows, child `irodori-cpu.exe` processes are assigned to a Job Object
configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` so they terminate
immediately even if this server process is force-killed.
"""

from __future__ import annotations

import argparse
import atexit
import base64
import ctypes
import hashlib
import json
import os
import random
import re
import signal
import struct
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional, Tuple

SAMPLE_RATE = 48000
MAX_PCM_BYTES = 5760000  # 60 s * 48000 Hz * 2 bytes
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
VALID_DECODERS = ("w384-48k", "w768-48k", "original")
_VOICE_NAME_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]{0,127}$")


class _WindowsKillOnCloseJob:
    """Best-effort Win32 Job Object that kills assigned children on close."""

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    def __init__(self) -> None:
        self._handle = None
        if os.name != "nt":
            return
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return

            class _BasicLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _ExtendedLimitInfo(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInfo),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = _ExtendedLimitInfo()
            info.BasicLimitInformation.LimitFlags = self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                ctypes.c_void_p(handle),
                self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
                return
            self._handle = handle
        except Exception:
            self._handle = None

    def assign(self, proc: subprocess.Popen) -> None:
        if not self._handle or os.name != "nt":
            return
        try:
            proc_handle = int(getattr(proc, "_handle", 0))
            if proc_handle:
                ctypes.windll.kernel32.AssignProcessToJobObject(
                    ctypes.c_void_p(self._handle),
                    ctypes.c_void_p(proc_handle),
                )
        except Exception:
            pass

    def close(self) -> None:
        if self._handle and os.name == "nt":
            try:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception:
                pass
            self._handle = None


def _gguf_pad(buf: bytearray, alignment: int = 32) -> None:
    rem = len(buf) % alignment
    if rem:
        buf.extend(b"\x00" * (alignment - rem))


def _gguf_put_str(buf: bytearray, s: str) -> None:
    b = s.encode("utf-8")
    buf.extend(struct.pack("<Q", len(b)))
    buf.extend(b)


def _gguf_skip_value(data: bytes, pos: int, vtype: int) -> int:
    scalar_sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    if vtype in scalar_sizes:
        return pos + scalar_sizes[vtype]
    if vtype == 8:
        (n,) = struct.unpack_from("<Q", data, pos)
        return pos + 8 + n
    if vtype == 9:
        atype, alen = struct.unpack_from("<IQ", data, pos)
        pos += 12
        if atype in scalar_sizes:
            return pos + scalar_sizes[atype] * alen
        for _ in range(alen):
            pos = _gguf_skip_value(data, pos, atype)
        return pos
    raise ValueError(f"unsupported GGUF metadata type: {vtype}")


def _read_model_codec_sha256(model_path: Path) -> str:
    """Read `irodori-tts.codec.sha256` from the model GGUF header."""
    scalar_sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    with model_path.open("rb") as f:
        if f.read(4) != b"GGUF":
            return ""
        version, _nt, nkv = struct.unpack("<IQQ", f.read(20))
        if version < 2:
            return ""

        def skip_val(vtype: int) -> None:
            if vtype in scalar_sizes:
                f.seek(scalar_sizes[vtype], os.SEEK_CUR)
            elif vtype == 8:
                (n,) = struct.unpack("<Q", f.read(8))
                f.seek(n, os.SEEK_CUR)
            elif vtype == 9:
                atype, alen = struct.unpack("<IQ", f.read(12))
                if atype in scalar_sizes:
                    f.seek(scalar_sizes[atype] * alen, os.SEEK_CUR)
                elif atype == 8:
                    for _ in range(alen):
                        (n,) = struct.unpack("<Q", f.read(8))
                        f.seek(n, os.SEEK_CUR)
                else:
                    for _ in range(alen):
                        skip_val(atype)
            else:
                raise ValueError(f"unsupported GGUF metadata type: {vtype}")

        for _ in range(nkv):
            (klen,) = struct.unpack("<Q", f.read(8))
            key = f.read(klen).decode("utf-8", errors="replace")
            (vtype,) = struct.unpack("<I", f.read(4))
            if key == "irodori-tts.codec.sha256" and vtype == 8:
                (vlen,) = struct.unpack("<Q", f.read(8))
                return f.read(vlen).decode("utf-8", errors="replace")
            skip_val(vtype)
    return ""


def _normalize_voice_gguf(content: bytes, model_codec_sha256: str) -> bytes:
    """Add `irodori-tts-voice.codec_sha256` when absent in speech.cpp v0.19+ embedding GGUFs."""
    if not model_codec_sha256 or len(content) < 24 or content[:4] != b"GGUF":
        return content
    version, nt, nkv = struct.unpack_from("<IQQ", content, 4)
    if version < 2 or nt != 1:
        return content
    pos = 24
    kvs: Dict[str, str] = {}
    for _ in range(nkv):
        (klen,) = struct.unpack_from("<Q", content, pos)
        pos += 8
        key = content[pos : pos + klen].decode("utf-8", errors="replace")
        pos += klen
        (vtype,) = struct.unpack_from("<I", content, pos)
        pos += 4
        if vtype == 8:
            (vlen,) = struct.unpack_from("<Q", content, pos)
            pos += 8
            kvs[key] = content[pos : pos + vlen].decode("utf-8", errors="replace")
            pos += vlen
        else:
            pos = _gguf_skip_value(content, pos, vtype)

    if "irodori-tts-voice.codec_sha256" in kvs:
        return content
    if kvs.get("general.architecture") != "irodori-tts-voice" or kvs.get("irodori-tts-voice.source") != "embedding":
        return content

    (tlen,) = struct.unpack_from("<Q", content, pos)
    pos += 8
    tname = content[pos : pos + tlen].decode("utf-8", errors="replace")
    pos += tlen
    (ndims,) = struct.unpack_from("<I", content, pos)
    pos += 4
    dims = struct.unpack_from(f"<{ndims}Q", content, pos)
    pos += 8 * ndims
    ttype, toff = struct.unpack_from("<IQ", content, pos)
    pos += 12
    if tname != "speaker" or ndims != 2 or ttype != 0:
        return content

    data_base = (pos + 31) & ~31
    elem_count = int(dims[0]) * int(dims[1])
    raw_bytes = content[data_base + toff : data_base + toff + elem_count * 4]
    if len(raw_bytes) != elem_count * 4:
        return content

    kv_buf = bytearray()
    for k, v in (
        ("general.architecture", "irodori-tts-voice"),
        ("speech.requires", kvs.get("speech.requires", "0.8.0")),
        ("irodori-tts-voice.source", "embedding"),
        ("irodori-tts-voice.codec_sha256", model_codec_sha256),
    ):
        _gguf_put_str(kv_buf, k)
        kv_buf.extend(struct.pack("<I", 8))
        _gguf_put_str(kv_buf, v)
    _gguf_put_str(kv_buf, "speech.layout")
    kv_buf.extend(struct.pack("<II", 4, 2))

    out = bytearray(b"GGUF")
    out.extend(struct.pack("<IQQ", 3, 1, 5))
    out.extend(kv_buf)
    _gguf_put_str(out, "speaker")
    out.extend(struct.pack("<IQQIQ", 2, dims[0], dims[1], 0, 0))
    _gguf_pad(out)
    out.extend(raw_bytes)
    _gguf_pad(out)
    return bytes(out)


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    data_len = len(pcm_bytes)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        data_len + 36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_len,
    )
    return header + pcm_bytes


def _parse_multipart_form_data(content_type: str, body: bytes) -> Tuple[Dict[str, str], Dict[str, Tuple[str, bytes]]]:
    """Minimal RFC 7578 multipart/form-data parser using stdlib only."""
    match = re.search(r'boundary=(?:"([^"]+)"|([^\s;]+))', content_type, re.IGNORECASE)
    if not match:
        raise ValueError("multipart boundary is missing")
    boundary = (match.group(1) or match.group(2)).encode("latin-1")
    delimiter = b"--" + boundary
    fields: Dict[str, str] = {}
    files: Dict[str, Tuple[str, bytes]] = {}

    for part in body.split(delimiter):
        if not part or part in (b"--", b"--\r\n", b"\r\n"):
            continue
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep < 0:
            continue
        header_block = part[:sep].decode("utf-8", errors="replace")
        content = part[sep + 4 :]
        name_match = re.search(r'name="([^"]+)"', header_block, re.IGNORECASE)
        if not name_match:
            continue
        field_name = name_match.group(1)
        filename_match = re.search(r'filename="([^"]*)"', header_block, re.IGNORECASE)
        if filename_match:
            files[field_name] = (filename_match.group(1), content)
        else:
            fields[field_name] = content.decode("utf-8", errors="replace")
    return fields, files


def _drain_stream(stream) -> None:
    try:
        while stream.readline():
            pass
    except Exception:
        pass


class IrodoriCpuService:
    def __init__(
        self,
        exe_path: Path,
        model_path: Path,
        codec_decoder: str = "w384-48k",
        threads: int = 0,
        cache_dir: Optional[Path] = None,
    ) -> None:
        self.exe_path = Path(exe_path).resolve()
        self.model_path = Path(model_path).resolve()
        if codec_decoder not in VALID_DECODERS:
            raise ValueError(f"Unsupported codec_decoder: {codec_decoder}")
        self.default_decoder = codec_decoder
        self.threads = max(0, int(threads))
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else (self.model_path.parent / "cache_irodori_cpu_voices")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._model_fp = self._compute_model_fp()
        self._codec_sha256 = _read_model_codec_sha256(self.model_path)

        self._lock = threading.Lock()
        self._job = _WindowsKillOnCloseJob()
        self._proc: Optional[subprocess.Popen] = None
        self._loaded_voices: Dict[str, str] = {}
        self._voice_map: Dict[str, Path] = {}
        self._stopping = False

    def _compute_model_fp(self) -> str:
        st = self.model_path.stat()
        raw = f"{self.model_path.name}:{st.st_size}:{st.st_mtime_ns}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:12]

    def _build_worker_cmd(self, voices_snapshot: Dict[str, Path]) -> list[str]:
        cmd = [str(self.exe_path), "worker", str(self.model_path), "--precision", "int8"]
        if self.threads > 0:
            cmd.extend(["--threads", str(self.threads)])
        for name in sorted(voices_snapshot):
            cmd.extend(["--add-voice", f"{name}={voices_snapshot[name]}"])
        return cmd

    def _stop_worker_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._loaded_voices = {}
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass
        for s in (proc.stdout, proc.stderr):
            try:
                if s:
                    s.close()
            except Exception:
                pass

    def _ensure_worker_locked(self, required_voice: str = "none") -> subprocess.Popen:
        if self._stopping:
            raise RuntimeError("server is stopping")

        need_restart = self._proc is None or self._proc.poll() is not None
        if not need_restart and required_voice != "none":
            expected_path = str(self._voice_map[required_voice])
            if self._loaded_voices.get(required_voice) != expected_path:
                need_restart = True

        if not need_restart and self._proc is not None:
            return self._proc

        self._stop_worker_locked()
        snapshot = dict(self._voice_map)
        cmd = self._build_worker_cmd(snapshot)
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.exe_path.parent),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        self._job.assign(proc)
        try:
            # Consume stderr header line then drain continuously so stderr never blocks.
            header_line = proc.stderr.readline().decode("utf-8", errors="replace").strip() if proc.stderr else ""
            if proc.stderr:
                threading.Thread(target=_drain_stream, args=(proc.stderr,), daemon=True).start()
            ready_raw = proc.stdout.readline().decode("utf-8", errors="replace").strip() if proc.stdout else ""
            if not ready_raw:
                raise RuntimeError(f"irodori-cpu worker exited before ready (stderr: {header_line})")
            ready = json.loads(ready_raw)
            if ready.get("type") != "ready":
                err = ready.get("error", {}) if isinstance(ready.get("error"), dict) else {}
                raise RuntimeError(err.get("message") or f"irodori-cpu worker failed to start: {ready_raw}")
        except Exception:
            self._proc = proc
            self._stop_worker_locked()
            raise

        self._proc = proc
        self._loaded_voices = {name: str(path) for name, path in snapshot.items()}
        return proc

    def start(self) -> None:
        with self._lock:
            self._ensure_worker_locked("none")

    def shutdown(self) -> None:
        with self._lock:
            self._stopping = True
            self._stop_worker_locked()
        self._job.close()

    def health(self) -> Tuple[bool, dict]:
        with self._lock:
            if self._stopping:
                return False, {"status": "stopping", "engine": "irodori-cpu"}
            alive = self._proc is not None and self._proc.poll() is None
            if not alive:
                try:
                    self._ensure_worker_locked("none")
                    alive = True
                except Exception as exc:
                    return False, {"status": "error", "engine": "irodori-cpu", "error": str(exc)}
            return True, {
                "status": "ok",
                "engine": "irodori-cpu",
                "device": "cpu",
                "model": self.model_path.name,
                "voices": ["none", *sorted(self._voice_map)],
                "loaded_voices": ["none", *sorted(self._loaded_voices)],
            }

    def register_voice(self, name: str, filename: str, content: bytes) -> Tuple[bool, dict]:
        voice_name = str(name or "").strip()
        if not voice_name or voice_name == "none" or not _VOICE_NAME_RE.match(voice_name):
            raise ValueError(f"invalid voice name: {voice_name!r}")
        if not content or len(content) < 24:
            raise ValueError("voice file is empty or too small")

        digest = hashlib.sha256(content).hexdigest()[:24]
        cached = False

        if content[:4] == b"GGUF":
            content = _normalize_voice_gguf(content, self._codec_sha256)
            norm_digest = hashlib.sha256(content).hexdigest()[:24]
            target = self.cache_dir / f"gguf_{norm_digest}.voice.gguf"
            if target.is_file() and target.stat().st_size >= 24:
                cached = True
            else:
                tmp = self.cache_dir / f".{target.stem}.{uuid.uuid4().hex[:8]}.tmp.gguf"
                try:
                    tmp.write_bytes(content)
                    os.replace(tmp, target)
                finally:
                    tmp.unlink(missing_ok=True)
        elif len(content) >= 44 and content[:4] == b"RIFF" and content[8:12] == b"WAVE":
            target = self.cache_dir / f"wav_{self._model_fp}_{digest}.voice.gguf"
            if target.is_file() and target.stat().st_size >= 24:
                cached = True
            else:
                tmp_wav = self.cache_dir / f".{target.stem}.{uuid.uuid4().hex[:8]}.tmp.wav"
                tmp_gguf = self.cache_dir / f".{target.stem}.{uuid.uuid4().hex[:8]}.tmp.gguf"
                try:
                    tmp_wav.write_bytes(content)
                    cmd = [str(self.exe_path), "voice", "--model", str(self.model_path)]
                    if self.threads > 0:
                        cmd.extend(["--threads", str(self.threads)])
                    cmd.extend([str(tmp_wav), str(tmp_gguf)])
                    res = subprocess.run(
                        cmd,
                        cwd=str(self.exe_path.parent),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=120,
                        creationflags=CREATE_NO_WINDOW,
                        check=False,
                    )
                    if res.returncode != 0 or not tmp_gguf.is_file() or tmp_gguf.stat().st_size < 24:
                        detail = (res.stderr or res.stdout or f"exit={res.returncode}").strip()
                        raise ValueError(f"failed to encode reference WAV: {detail}")
                    os.replace(tmp_gguf, target)
                finally:
                    tmp_wav.unlink(missing_ok=True)
                    tmp_gguf.unlink(missing_ok=True)
        else:
            raise ValueError(f"unsupported voice file format: {filename}")

        with self._lock:
            self._voice_map[voice_name] = target
        return cached, {"status": "ok", "name": voice_name, "cached": cached, "file": target.name}

    def synthesize(self, payload: dict) -> Tuple[bytes, int]:
        text = str(payload.get("input", payload.get("text", "")) or "")
        if not text.strip():
            raise ValueError("input is empty")
        voice = str(payload.get("voice") or "none").strip() or "none"
        decoder = str(payload.get("codec_decoder") or self.default_decoder).strip()
        if decoder == "auto" or not decoder:
            decoder = self.default_decoder
        if decoder not in VALID_DECODERS:
            raise ValueError(f"unsupported codec_decoder: {decoder}")

        raw_seed = payload.get("seed")
        seed = int(raw_seed) if raw_seed is not None else random.randint(0, (1 << 31) - 1)
        if seed < 0:
            raise ValueError("seed must be non-negative")

        req = {
            "type": "synthesize",
            "id": uuid.uuid4().hex,
            "voice": voice,
            "text": text,
            "seed": seed,
            "codec_decoder": decoder,
        }
        if voice == "none":
            caption = str(payload.get("voice_caption") or "").strip()
            if caption:
                req["voice_caption"] = caption
        instructions = str(payload.get("instructions") or "").strip()
        if instructions:
            req["instructions"] = instructions
        for opt_key in ("duration_scale", "speed", "seconds", "keep_tail"):
            if opt_key in payload and payload[opt_key] is not None:
                req[opt_key] = payload[opt_key]

        line = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

        with self._lock:
            if voice != "none" and voice not in self._voice_map:
                raise KeyError(f"unknown voice: {voice}")
            proc = self._ensure_worker_locked(voice)
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(line)
                proc.stdin.flush()
                pcm = bytearray()
                seq = 0
                while True:
                    resp_raw = proc.stdout.readline().decode("utf-8", errors="replace")
                    if not resp_raw:
                        raise RuntimeError("irodori-cpu worker terminated unexpectedly")
                    msg = json.loads(resp_raw)
                    mtype = msg.get("type")
                    if mtype == "chunk":
                        if int(msg.get("seq", -1)) != seq:
                            raise RuntimeError("unexpected chunk sequence from irodori-cpu worker")
                        seq += 1
                        chunk = base64.b64decode(msg.get("pcm", ""))
                        if len(pcm) + len(chunk) > MAX_PCM_BYTES:
                            raise ValueError("generated audio exceeds 60 s limit; shorten input chunk")
                        pcm.extend(chunk)
                    elif mtype == "end":
                        if msg.get("stop") != "complete" or not pcm:
                            raise RuntimeError(f"incomplete synthesis response: {msg.get('stop')}")
                        expected_samples = int(msg.get("samples", -1))
                        if expected_samples >= 0 and len(pcm) != expected_samples * 2:
                            raise RuntimeError("PCM sample count mismatch from irodori-cpu worker")
                        return _pcm_to_wav(bytes(pcm), SAMPLE_RATE), seed
                    elif mtype == "error":
                        err = msg.get("error", {}) if isinstance(msg.get("error"), dict) else {}
                        raise ValueError(err.get("message") or f"irodori-cpu error: {msg}")
                    else:
                        raise RuntimeError(f"unexpected message from irodori-cpu worker: {msg}")
            except (BrokenPipeError, OSError, RuntimeError):
                self._stop_worker_locked()
                raise


def _make_handler(service: IrodoriCpuService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "IrodoriCpuServer/1.0"

        def log_message(self, fmt: str, *args) -> None:
            print(f"[irodori-cpu] {self.address_string()} {fmt % args}", flush=True)

        def _send_json(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            if path == "/health":
                ok, info = service.health()
                self._send_json(200 if ok else 503, info)
            else:
                self._send_json(404, {"error": {"message": "not_found"}})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0].rstrip("/") or "/"
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if path == "/shutdown":
                    service.shutdown()
                    self._send_json(200, {"status": "stopping"})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if path == "/speech/voices":
                    if length <= 0 or length > 32 * 1024 * 1024:
                        raise ValueError("invalid upload size")
                    body = self.rfile.read(length)
                    ctype = self.headers.get("Content-Type", "")
                    fields, files = _parse_multipart_form_data(ctype, body)
                    voice_name = fields.get("name", "")
                    if "file" not in files:
                        raise ValueError("missing 'file' upload")
                    filename, content = files["file"]
                    _, info = service.register_voice(voice_name, filename, content)
                    self._send_json(200, info)
                    return
                if path == "/v1/audio/speech":
                    if length <= 0 or length > 2 * 1024 * 1024:
                        raise ValueError("invalid JSON request size")
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(payload, dict):
                        raise ValueError("JSON object expected")
                    wav_bytes, seed = service.synthesize(payload)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_bytes)))
                    self.send_header("X-Speech-Seed", str(seed))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(wav_bytes)
                    return
                self._send_json(404, {"error": {"message": "not_found"}})
            except KeyError as exc:
                self._send_json(404, {"error": {"message": str(exc).strip("'")}})
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": {"message": str(exc)}})
            except Exception as exc:
                self._send_json(500, {"error": {"message": str(exc)}})

    return Handler


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, help="Path to irodori-cpu.exe")
    parser.add_argument("--model", required=True, help="Path to PDD GGUF model")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--codec-decoder", default="w384-48k", choices=VALID_DECODERS)
    parser.add_argument("--threads", type=int, default=0)
    parser.add_argument("--cache-dir", default="")
    args = parser.parse_args(argv)

    service = IrodoriCpuService(
        exe_path=Path(args.exe),
        model_path=Path(args.model),
        codec_decoder=args.codec_decoder,
        threads=args.threads,
        cache_dir=Path(args.cache_dir) if args.cache_dir else None,
    )
    atexit.register(service.shutdown)

    def _on_signal(_signum, _frame):
        service.shutdown()
        raise SystemExit(0)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    service.start()
    server = ThreadingHTTPServer((args.host, args.port), _make_handler(service))
    print(f"[irodori-cpu] listening on http://{args.host}:{args.port} (model={service.model_path.name}, decoder={service.default_decoder})", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        service.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
