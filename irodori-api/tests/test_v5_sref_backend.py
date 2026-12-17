import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from kurisu_voice.backends.speech_cpp import (
    SpeechCppBackend,
    apply_peak_headroom,
    clean_ref_wav_bytes,
    sanitize_pdd_text,
    split_japanese_sentences,
)

NATIVE_HOST_DIR = Path(__file__).resolve().parents[2] / "native-host"


def _make_wav(seconds=0.2, rate=24000, amplitude=0):
    buf = io.BytesIO()
    frames = int(rate * seconds)
    sample = int(max(-32767, min(32767, amplitude)))
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(sample.to_bytes(2, "little", signed=True) * frames)
    return buf.getvalue()


class _FakeSpeechServer:
    def __init__(self):
        self.speech_requests = []
        self.voice_uploads = []
        self.registered = set()
        self.fail_first_unknown = False
        self.response_seed = None
        self.custom_wav = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/health":
                    body = b'{"status":"ok"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length)
                if self.path == "/speech/voices":
                    # Extract name= from multipart body simply
                    text = raw.decode("latin1")
                    name = "unknown"
                    marker = 'name="name"\r\n\r\n'
                    if marker in text:
                        name = text.split(marker, 1)[1].split("\r\n", 1)[0]
                    outer.voice_uploads.append(name)
                    outer.registered.add(name)
                    body = json.dumps({"ok": True, "name": name}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/v1/audio/speech":
                    payload = json.loads(raw.decode("utf-8"))
                    outer.speech_requests.append(payload)
                    voice = payload.get("voice", "")
                    if outer.fail_first_unknown and not voice.startswith("sref:"):
                        outer.fail_first_unknown = False
                        outer.registered.discard(voice)
                        err = b'{"error":{"message":"voice not found"}}'
                        self.send_response(404)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err)))
                        self.end_headers()
                        self.wfile.write(err)
                        return
                    wav = outer.custom_wav if outer.custom_wav is not None else _make_wav()
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
                    if outer.response_seed is not None:
                        self.send_header("X-Speech-Seed", str(outer.response_seed))
                    self.end_headers()
                    self.wfile.write(wav)
                    return

                self.send_response(404)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class V5SrefBackendTests(unittest.TestCase):
    def test_sref_payload_excludes_v3_duration_offset_and_toggles_voice_stable(self):
        mock = _FakeSpeechServer()
        try:
            url = f"http://127.0.0.1:{mock.port}/v1/audio/speech"
            backend = SpeechCppBackend(url, voice_stable=False, duration_scale=1.05, num_steps=40)
            self.assertTrue(backend.health())
            wav = backend.synthesize_chunk("こんにちは", options={"sref": "12345", "voice_stable": False})
            self.assertTrue(wav.startswith(b"RIFF"))
            backend.synthesize_chunk("安定モード", options={"sref": "sref:10:0.5,20:0.5?t=0.8", "voice_stable": True})

            self.assertEqual(len(mock.speech_requests), 2)
            req0, req1 = mock.speech_requests
            self.assertEqual(req0["voice"], "sref:12345")
            self.assertEqual(req0["duration_scale"], 1.05)
            self.assertFalse(req0["voice_stable"])
            self.assertNotIn("duration_offset_seconds", req0)
            self.assertEqual(req1["voice"], "sref:10:0.5,20:0.5?t=0.8")
            self.assertTrue(req1["voice_stable"])
            self.assertEqual(mock.voice_uploads, [])
        finally:
            mock.close()

    def test_wav_registration_cache_and_reregister_on_restart(self):
        mock = _FakeSpeechServer()
        try:
            with tempfile.TemporaryDirectory() as folder:
                wav_path = Path(folder) / "ref.wav"
                wav_path.write_bytes(_make_wav(0.5))
                url = f"http://127.0.0.1:{mock.port}/v1/audio/speech"
                backend = SpeechCppBackend(url)
                backend.synthesize_chunk("一回", voice_ref=str(wav_path))
                backend.synthesize_chunk("二回", voice_ref=str(wav_path))
                self.assertEqual(len(mock.voice_uploads), 1)
                mock.fail_first_unknown = True
                backend.synthesize_chunk("再登録", voice_ref=str(wav_path))
                self.assertEqual(len(mock.voice_uploads), 2)
        finally:
            mock.close()

    def test_speaker_safetensors_stages_converts_and_caches_voice_gguf(self):
        mock = _FakeSpeechServer()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                speech_bin = root / "speech.exe"
                model_path = root / "Irodori-TTS-1.3B-sref-v5-Q8_0.gguf"
                embed = root / "speaker.safetensors"
                cache_dir = root / "cache"
                speech_bin.write_bytes(b"exe")
                model_path.write_bytes(b"gguf")
                embed.write_bytes(b"fake-safetensors")
                seen_cmds = []

                def fake_run(cmd, **kwargs):
                    seen_cmds.append(cmd)
                    Path(cmd[4]).write_bytes(b"GGUF" + b"\x00" * 32)
                    class Res:
                        returncode = 0
                        stdout = ""
                        stderr = ""
                    return Res()

                url = f"http://127.0.0.1:{mock.port}/v1/audio/speech"
                backend = SpeechCppBackend(url, speech_bin=str(speech_bin), model_path=str(model_path), cache_dir=cache_dir)
                with patch("kurisu_voice.backends.speech_cpp.subprocess.run", side_effect=fake_run):
                    backend.synthesize_chunk("変換", options={"speaker_embedding_path": str(embed)})
                    backend.synthesize_chunk("キャッシュ", options={"speaker_embedding_path": str(embed)})

                self.assertEqual(len(seen_cmds), 1)
                self.assertTrue(seen_cmds[0][3].endswith(".speaker.safetensors"))
                self.assertEqual(len(mock.voice_uploads), 1)
                self.assertTrue(mock.voice_uploads[0].startswith("emb_"))
        finally:
            mock.close()

    def test_api_state_rejects_sref_on_v3_and_allows_on_v5_sref(self):
        import kurisu_voice_api as api
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            voices_path = root / "config" / "voices.json"
            voices_path.write_text(json.dumps({"version": 1, "voices": [{"id": "s1", "name": "S1", "sref": "sref:999"}]}), encoding="utf-8")
            with patch.object(api, "VOICES_CONFIG_PATH", voices_path):
                api.STATE.reload()
                with self.assertRaises(ValueError):
                    api.STATE.engine(voice_id="s1", engine_name="standard")
                _, eng = api.STATE.engine(voice_id="s1", engine_name="v5_sref_stable")
                self.assertIsInstance(eng.backend, SpeechCppBackend)
                self.assertTrue(eng.backend.voice_stable)
                self.assertEqual(eng.profile["default_sref"], "sref:999")
        api.STATE.reload()

    def test_native_host_sref_crud_and_zero_restart_toggle(self):
        sys.path.insert(0, str(NATIVE_HOST_DIR))
        try:
            import irodori_native_host as nh
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "config").mkdir()
                (root / "logs").mkdir()
                speech_bin = root / "speech.exe"
                model_path = root / "model.gguf"
                speech_bin.write_bytes(b"exe")
                model_path.write_bytes(b"gguf")
                config = {
                    "root": root,
                    "chrome_extension_id": "a" * 32,
                    "firefox_extension_id": "irodori-voice-reader@local",
                    "health_url": "http://127.0.0.1:18765/health",
                    "backend_health_url": "http://127.0.0.1:18091/health",
                    "v5_sref_backend_health_url": "http://127.0.0.1:18092/health",
                    "v5_sref_executable": str(speech_bin),
                    "v5_sref_model": str(model_path),
                    "v5_sref_port": 18092,
                    "startup_timeout_seconds": 10.0,
                    "startup_poll_interval_seconds": 0.25,
                }
                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), patch.object(nh, "_reload_api", return_value={"status": "stopped"}):
                    imp = nh.import_voice({"id": "seedx", "name": "SeedX", "voiceType": "sref", "sref": "12345"}, config)
                    self.assertTrue(imp["ok"])
                    st = nh.voice_state(config)
                    self.assertEqual(st["voices"][0]["type"], "sref")
                    self.assertTrue(st["voices"][0]["fileExists"])
                    nh.update_voice({"id": "seedx", "name": "SeedY", "voiceType": "sref", "sref": "1:0.5,2:0.5"}, config)
                    st2 = nh.voice_state(config)
                    self.assertEqual(st2["voices"][0]["reference"], "sref:1:0.5,2:0.5")

                    def fake_health(url):
                        return {"running": ("18092" in url or "18765" in url), "health": {"status": "ok"}}

                    with patch.object(nh, "_http_health", side_effect=fake_health), patch.object(nh, "_start_unified_engine_async_unlocked") as start_mock:
                        res = nh.switch_engine_async(config, "v5_sref_stable", "tok1")
                        self.assertTrue(res["ok"])
                        self.assertTrue(res["running"])
                        self.assertFalse(res["restarted"])
                        start_mock.assert_not_called()
        finally:
            if str(NATIVE_HOST_DIR) in sys.path:
                sys.path.remove(str(NATIVE_HOST_DIR))

    def test_preview_sref_endpoint(self):
        import kurisu_voice_api as api

        mock = _FakeSpeechServer()
        had_voices_file = api.VOICES_CONFIG_PATH.is_file()
        voices_before = api.VOICES_CONFIG_PATH.read_bytes() if had_voices_file else None
        server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post_preview(payload):
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/preview/sref",
                data=data,
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": "moz-extension://test-preview-origin",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as err:
                return err.code, dict(err.headers), err.read()

        try:
            with patch.object(api.STATE, "api", {"port": port, "max_input_chars": 4000}), \
                 patch.object(api, "trusted_extension_origin", return_value=True), \
                 patch.dict(api.STATE.engine_configs["v5_sref"], {"irodori_v5_sref_api_url": f"http://127.0.0.1:{mock.port}/v1/audio/speech"}), \
                 patch.dict(api.STATE.engine_configs["v5_sref_stable"], {"irodori_v5_sref_api_url": f"http://127.0.0.1:{mock.port}/v1/audio/speech"}):

                code, headers, body = post_preview({"sref": "12345", "input": "テストです。", "engine": "v5_sref"})
                self.assertEqual(code, 200)
                self.assertEqual(body[:4], b"RIFF")
                self.assertEqual(headers.get("X-Irodori-Sref"), "sref:12345")
                self.assertEqual(mock.speech_requests[-1]["voice"], "sref:12345")
                self.assertFalse(mock.speech_requests[-1]["voice_stable"])

                code2, headers2, body2 = post_preview({"sref": "sref:100:0.6,200:0.4", "input": "ブレンドです。", "engine": "v5_sref_stable"})
                self.assertEqual(code2, 200)
                self.assertEqual(body2[:4], b"RIFF")
                self.assertEqual(headers2.get("X-Irodori-Sref"), "sref:100:0.6,200:0.4")
                self.assertTrue(mock.speech_requests[-1]["voice_stable"])

                code_v3, _, body_v3 = post_preview({"sref": "12345", "input": "v3拒否", "engine": "standard"})
                self.assertEqual(code_v3, 400)
                self.assertEqual(json.loads(body_v3.decode("utf-8"))["error"], "v5_sref_required")

                code_bad, _, _ = post_preview({"sref": "invalid_seed", "input": "不正", "engine": "v5_sref"})
                self.assertEqual(code_bad, 400)

                with patch.object(api.SpeechCppBackend, "health", return_value=False):
                    code_down, _, body_down = post_preview({"sref": "12345", "input": "停止中", "engine": "v5_sref"})
                    self.assertEqual(code_down, 503)
                    self.assertEqual(json.loads(body_down.decode("utf-8"))["error"], "backend_unavailable")

            if had_voices_file:
                self.assertEqual(api.VOICES_CONFIG_PATH.read_bytes(), voices_before)
            else:
                self.assertFalse(api.VOICES_CONFIG_PATH.exists())
        finally:
            server.shutdown()
            server.server_close()
            mock.close()

    def test_v5_pdd_payload_excludes_unsupported_fields_and_shares_speaker_cache(self):
        mock = _FakeSpeechServer()
        try:
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                speech_bin = root / "speech.exe"
                model_path = root / "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf"
                embed = root / "speaker.safetensors"
                cache_dir = root / "cache"
                speech_bin.write_bytes(b"exe")
                model_path.write_bytes(b"pdd4-gguf-bytes")
                embed.write_bytes(b"fake-safetensors")
                seen_cmds = []

                def fake_run(cmd, **kwargs):
                    seen_cmds.append(cmd)
                    Path(cmd[4]).write_bytes(b"GGUF" + b"\x00" * 32)
                    class Res:
                        returncode = 0
                        stdout = ""
                        stderr = ""
                    return Res()

                gpu_url = f"http://127.0.0.1:{mock.port}/v1/audio/speech"
                # Simulate separate port key in _SHARED_REGISTERED_VOICES for CPU backend
                cpu_url = f"http://localhost:{mock.port}/v1/audio/speech"
                pdd_gpu = SpeechCppBackend(
                    gpu_url, speech_bin=str(speech_bin), model_path=str(model_path),
                    mode="v5_pdd", codec_decoder="w384-48k", cache_dir=cache_dir,
                )
                pdd_cpu = SpeechCppBackend(
                    cpu_url, speech_bin=str(speech_bin), model_path=str(model_path),
                    mode="v5_pdd", codec_decoder="w384-48k", cache_dir=cache_dir,
                )

                # Voice Caption payload check
                wav = pdd_gpu.synthesize_chunk("テストです。", options={"voice_caption": "落ち着いた女性", "num_steps": 40, "voice_stable": True})
                self.assertTrue(wav.startswith(b"RIFF"))
                cap_req = mock.speech_requests[-1]
                self.assertEqual(cap_req["voice"], "none")
                self.assertEqual(cap_req["voice_caption"], "落ち着いた女性")
                self.assertEqual(cap_req["codec_decoder"], "w384-48k")
                for forbidden in ("steps", "cfg_scale_text", "cfg_scale_speaker", "cfg_scale_tag", "voice_stable", "duration_offset_seconds"):
                    self.assertNotIn(forbidden, cap_req)

                # Speaker embedding conversion shared between GPU & CPU for same model
                with patch("kurisu_voice.backends.speech_cpp.subprocess.run", side_effect=fake_run):
                    pdd_gpu.synthesize_chunk("GPU側", options={"speaker_embedding_path": str(embed)})
                    pdd_cpu.synthesize_chunk("CPU側", options={"speaker_embedding_path": str(embed)})
                self.assertEqual(len(seen_cmds), 1)
                cached_files = list(cache_dir.glob("v5_pdd_*.voice.gguf"))
                self.assertEqual(len(cached_files), 1)
        finally:
            mock.close()

    def test_preview_caption_endpoint(self):
        import kurisu_voice_api as api

        mock = _FakeSpeechServer()
        had_voices_file = api.VOICES_CONFIG_PATH.is_file()
        voices_before = api.VOICES_CONFIG_PATH.read_bytes() if had_voices_file else None
        server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post_preview(payload):
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/preview/caption",
                data=data,
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": "moz-extension://test-preview-origin",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as err:
                return err.code, dict(err.headers), err.read()

        try:
            with patch.object(api.STATE, "api", {"port": port, "max_input_chars": 4000}), \
                 patch.object(api, "trusted_extension_origin", return_value=True), \
                 patch.dict(api.STATE.engine_configs["v5_pdd4_gpu"], {"irodori_v5_pdd4_gpu_api_url": f"http://127.0.0.1:{mock.port}/v1/audio/speech"}), \
                 patch.dict(api.STATE.engine_configs["v5_pdd2_cpu"], {"irodori_v5_pdd2_cpu_api_url": f"http://127.0.0.1:{mock.port}/v1/audio/speech"}):

                code, headers, body = post_preview({"voice_caption": "落ち着いた女性", "input": "こんにちは。", "engine": "v5_pdd4_gpu", "codec_decoder": "original"})
                self.assertEqual(code, 200)
                self.assertEqual(body[:4], b"RIFF")
                self.assertEqual(headers.get("X-Irodori-Engine"), "v5_pdd4_gpu")
                self.assertEqual(mock.speech_requests[-1]["voice"], "none")
                self.assertEqual(mock.speech_requests[-1]["voice_caption"], "落ち着いた女性")
                self.assertEqual(mock.speech_requests[-1]["codec_decoder"], "original")
                self.assertNotIn("steps", mock.speech_requests[-1])
                self.assertNotIn("voice_stable", mock.speech_requests[-1])

                code_sref, _, body_sref = post_preview({"voice_caption": "落ち着いた女性", "input": "拒否", "engine": "v5_sref"})
                self.assertEqual(code_sref, 400)
                self.assertEqual(json.loads(body_sref.decode("utf-8"))["error"], "v5_pdd_required")

                code_empty, _, _ = post_preview({"voice_caption": "   ", "input": "空", "engine": "v5_pdd4_gpu"})
                self.assertEqual(code_empty, 400)

                with patch.object(api.SpeechCppBackend, "health", return_value=False):
                    code_down, _, body_down = post_preview({"voice_caption": "落ち着いた女性", "input": "停止中", "engine": "v5_pdd2_cpu"})
                    self.assertEqual(code_down, 503)
                    self.assertEqual(json.loads(body_down.decode("utf-8"))["error"], "backend_unavailable")

            if had_voices_file:
                self.assertEqual(api.VOICES_CONFIG_PATH.read_bytes(), voices_before)
            else:
                self.assertFalse(api.VOICES_CONFIG_PATH.exists())
        finally:
            server.shutdown()
            server.server_close()
            mock.close()

    def test_native_host_voice_caption_crud_and_pdd_switch(self):
        sys.path.insert(0, str(NATIVE_HOST_DIR))
        try:
            import irodori_native_host as nh
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "config").mkdir()
                (root / "logs").mkdir()
                pdd_bin = root / "speech-v0.19.0.exe"
                pdd4_model = root / "pdd4.gguf"
                pdd2_model = root / "pdd2.gguf"
                for p in (pdd_bin, pdd4_model, pdd2_model):
                    p.write_bytes(b"stub")
                config = {
                    "root": root,
                    "chrome_extension_id": "a" * 32,
                    "firefox_extension_id": "irodori-voice-reader@local",
                    "health_url": "http://127.0.0.1:18765/health",
                    "backend_health_url": "http://127.0.0.1:18091/health",
                    "v5_sref_backend_health_url": "http://127.0.0.1:18092/health",
                    "backend_health_urls": {
                        "v3": "http://127.0.0.1:18091/health",
                        "v5_sref": "http://127.0.0.1:18092/health",
                        "v5_pdd4_gpu": "http://127.0.0.1:18093/health",
                        "v5_pdd4_cpu": "http://127.0.0.1:18094/health",
                        "v5_pdd2_gpu": "http://127.0.0.1:18095/health",
                        "v5_pdd2_cpu": "http://127.0.0.1:18096/health",
                    },
                    "v5_pdd_executable": str(pdd_bin),
                    "v5_pdd4_model": str(pdd4_model),
                    "v5_pdd2_model": str(pdd2_model),
                    "v5_pdd_host": "127.0.0.1",
                    "v5_pdd4_gpu_port": 18093,
                    "v5_pdd4_cpu_port": 18094,
                    "v5_pdd2_gpu_port": 18095,
                    "v5_pdd2_cpu_port": 18096,
                    "startup_timeout_seconds": 10.0,
                    "startup_poll_interval_seconds": 0.25,
                }
                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), patch.object(nh, "_reload_api", return_value={"status": "stopped"}):
                    imp = nh.import_voice({"id": "cap1", "name": "Calm", "voiceType": "voice_caption", "voice_caption": "落ち着いた女性\nゆっくり"}, config)
                    self.assertTrue(imp["ok"])
                    st = nh.voice_state(config)
                    self.assertEqual(st["voices"][0]["type"], "voice_caption")
                    self.assertEqual(st["voices"][0]["reference"], "落ち着いた女性 ゆっくり")
                    nh.update_voice({"id": "cap1", "name": "Calm2", "voiceType": "voice_caption", "voice_caption": "明るい女性"}, config)
                    st2 = nh.voice_state(config)
                    self.assertEqual(st2["voices"][0]["reference"], "明るい女性")
                    nh.delete_voice({"id": "cap1"}, config)
                    self.assertEqual(nh.voice_state(config)["voices"], [])

                    # Switching from running v5_sref to v5_pdd4_gpu must stop v5_sref before starting
                    def fake_health(url):
                        return {"running": "18092" in url, "health": {"status": "ok"} if "18092" in url else None}

                    stopped_groups = []
                    with patch.object(nh, "_http_health", side_effect=fake_health), \
                         patch.object(nh, "_stop_backend_group_unlocked", side_effect=lambda cfg, grp: stopped_groups.append(grp)), \
                         patch.object(nh, "_launch_script_async", return_value={"state": "running", "pid": 1234}) as launch_mock:
                        res = nh.switch_engine_async(config, "v5_pdd4_gpu", "tok2")
                        self.assertTrue(res["ok"])
                        self.assertEqual(stopped_groups, ["v5_sref"])
                        launch_mock.assert_called_once()
        finally:
            if str(NATIVE_HOST_DIR) in sys.path:
                sys.path.remove(str(NATIVE_HOST_DIR))

    def test_pdd_sanitize_split_clean_ref_headroom_and_decoder_override(self):
        import kurisu_voice_api as api
        import numpy as np
        import soundfile as sf

        # 1. sanitize_pdd_text: strip HTML/XML-like markup, keep inequalities and v5 emotion tags
        self.assertEqual(
            sanitize_pdd_text("回答<model-response>と a < b と x < 10 > 5 と <whisper>内緒</whisper>です。"),
            "回答と a < b と x < 10 > 5 と <whisper>内緒</whisper>です。",
        )
        self.assertEqual(
            split_japanese_sentences("一文目です。二文目かな？「三文目！」"),
            ["一文目です。", "二文目かな？", "「三文目！」"],
        )

        # 2. apply_peak_headroom: 0 dBFS peak scaled to <= -1.0 dBFS, -3 dBFS byte-for-byte untouched
        hot_wav = _make_wav(seconds=0.1, rate=48000, amplitude=32760)
        limited = apply_peak_headroom(hot_wav, max_peak_db=-1.0)
        arr_lim, _ = sf.read(io.BytesIO(limited), dtype="float32")
        self.assertLessEqual(float(np.max(np.abs(arr_lim))), 0.892)
        self.assertEqual(int(np.sum(np.abs(arr_lim) >= 0.999)), 0)

        quiet_wav = _make_wav(seconds=0.1, rate=48000, amplitude=23000)  # ~-3.0 dBFS
        self.assertEqual(apply_peak_headroom(quiet_wav, max_peak_db=-1.0), quiet_wav)

        mock = _FakeSpeechServer()
        mock.response_seed = 987654321
        mock.custom_wav = hot_wav
        try:
            with tempfile.TemporaryDirectory() as folder:
                ref_wav = Path(folder) / "ref.wav"
                sr = 24000
                t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False, dtype=np.float32)
                tone = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
                silence = np.zeros(int(sr * 0.9), dtype=np.float32)
                sf.write(str(ref_wav), np.concatenate([silence[:4800], tone, silence, tone, silence[:4800]]), sr, subtype="PCM_16")
                orig_bytes = ref_wav.read_bytes()

                cleaned_bytes, _, was_cleaned = clean_ref_wav_bytes(ref_wav)
                self.assertTrue(was_cleaned)
                self.assertLess(len(cleaned_bytes), len(orig_bytes))
                self.assertEqual(ref_wav.read_bytes(), orig_bytes)  # Source file untouched

                url = f"http://127.0.0.1:{mock.port}/v1/audio/speech"
                pdd = SpeechCppBackend(url, mode="v5_pdd", codec_decoder="w768-48k")
                sref = SpeechCppBackend(url, mode="v5_sref")

                # Multi-sentence input splits for PDD, strips <model-response>, propagates seed, cleans ref -> ref_cln_*, and limits peak
                out_wav = pdd.synthesize_chunk("一文目<model-response>です。二文目です。", voice_ref=str(ref_wav), options={"codec_decoder": "original"})
                self.assertEqual(len(mock.speech_requests), 2)
                self.assertEqual(mock.speech_requests[0]["input"], "一文目です。")
                self.assertEqual(mock.speech_requests[1]["input"], "二文目です。")
                self.assertEqual(mock.speech_requests[0]["codec_decoder"], "original")
                self.assertEqual(mock.speech_requests[1]["seed"], 987654321)
                self.assertTrue(mock.voice_uploads[0].startswith("ref_cln_"))
                out_arr, _ = sf.read(io.BytesIO(out_wav), dtype="float32")
                self.assertLessEqual(float(np.max(np.abs(out_arr))), 0.892)

                # v5_sref stays isolated: raw ref_* and single unsplit request
                mock.speech_requests.clear()
                mock.voice_uploads.clear()
                sref.synthesize_chunk("一文目です。二文目です。", voice_ref=str(ref_wav))
                self.assertEqual(len(mock.speech_requests), 1)
                self.assertTrue(mock.voice_uploads[0].startswith("ref_"))
                self.assertFalse(mock.voice_uploads[0].startswith("ref_cln_"))

                # Default decoder checks: GPU -> w768-48k, CPU -> w384-48k when "auto"
                self.assertEqual(api.default_pdd_codec_decoder("v5_pdd4_gpu", {"v5_pdd_codec_decoder": "auto"}, {}), "w768-48k")
                self.assertEqual(api.default_pdd_codec_decoder("v5_pdd2_cpu", {"v5_pdd_codec_decoder": "auto"}, {}), "w384-48k")
                self.assertEqual(api.default_pdd_codec_decoder("v5_pdd2_gpu", {}, {"irodori_v5_pdd_codec_decoder": "original"}), "original")
        finally:
            mock.close()


if __name__ == "__main__":
    unittest.main()
