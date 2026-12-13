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

from kurisu_voice.backends.speech_cpp import SpeechCppBackend

NATIVE_HOST_DIR = Path(__file__).resolve().parents[2] / "native-host"


def _make_wav(seconds=0.2):
    buf = io.BytesIO()
    rate = 24000
    frames = int(rate * seconds)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


class _FakeSpeechServer:
    def __init__(self):
        self.speech_requests = []
        self.voice_uploads = []
        self.registered = set()
        self.fail_first_unknown = False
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
                    wav = _make_wav()
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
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
                        return {"running": "18091" not in url, "health": {"status": "ok"}}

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


if __name__ == "__main__":
    unittest.main()
