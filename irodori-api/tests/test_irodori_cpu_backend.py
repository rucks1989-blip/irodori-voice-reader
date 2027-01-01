import base64
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer

import requests

API_ROOT = Path(__file__).resolve().parents[1]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

import irodori_cpu_server as srv


def _make_wav_bytes(samples=480):
    pcm = struct.pack(f"<{samples}h", *([1200] * samples))
    return srv._pcm_to_wav(pcm, 48000)


class _FakeWorkerScript:
    """Writes a tiny Python worker script simulating `irodori-cpu.exe`."""

    @staticmethod
    def write(path: Path, counter_file: Path) -> None:
        code = f"""
import base64, json, os, struct, sys
from pathlib import Path

args = sys.argv[1:]
counter_path = Path(r"{counter_file}")
if args and args[0] == "voice":
    counts = json.loads(counter_path.read_text("utf-8")) if counter_path.exists() else {{}}
    counts["voice_calls"] = counts.get("voice_calls", 0) + 1
    counter_path.write_text(json.dumps(counts), "utf-8")
    out = Path(args[-1])
    out.write_bytes(b"GGUF" + b"\\x00" * 40)
    sys.exit(0)

if args and args[0] == "worker":
    voices = ["none"]
    i = 0
    while i < len(args):
        if args[i] == "--add-voice" and i + 1 < len(args):
            voices.append(args[i + 1].split("=", 1)[0])
            i += 2
            continue
        i += 1
    counts = json.loads(counter_path.read_text("utf-8")) if counter_path.exists() else {{}}
    counts["worker_starts"] = counts.get("worker_starts", 0) + 1
    counts["last_voices"] = voices
    counter_path.write_text(json.dumps(counts), "utf-8")
    sys.stderr.write("kernels: avx2, int8, 4 threads\\n")
    sys.stderr.flush()
    sys.stdout.write(json.dumps({{"type": "ready", "model": {{"sample_rate": 48000, "voices": voices, "low_memory": False}}}}) + "\\n")
    sys.stdout.flush()
    for line in sys.stdin:
        req = json.loads(line)
        if req.get("type") != "synthesize":
            continue
        pcm = struct.pack("<240h", *([1500] * 240))
        sys.stdout.write(json.dumps({{"type": "chunk", "id": req["id"], "seq": 0, "pcm": base64.b64encode(pcm).decode("ascii")}}) + "\\n")
        sys.stdout.write(json.dumps({{"type": "end", "id": req["id"], "stop": "complete", "samples": 240}}) + "\\n")
        sys.stdout.flush()
"""
        path.write_text(code, encoding="utf-8")


class IrodoriCpuServerTests(unittest.TestCase):
    def test_health_caption_wav_cache_gguf_and_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            model = tdir / "dummy.gguf"
            model.write_bytes(b"GGUF" + b"\x00" * 64)
            counter = tdir / "counts.json"
            fake_script = tdir / "fake_irodori_cpu.py"
            _FakeWorkerScript.write(fake_script, counter)

            # Use a tiny subclass so we can invoke the Python fake worker directly.
            class _TestService(srv.IrodoriCpuService):
                def _build_worker_cmd(self, voices_snapshot):
                    cmd = [sys.executable, str(fake_script), "worker", str(self.model_path)]
                    for name in sorted(voices_snapshot):
                        cmd.extend(["--add-voice", f"{name}={voices_snapshot[name]}"])
                    return cmd

            original_run = srv.subprocess.run

            def _patched_run(cmd, *args, **kwargs):
                if cmd and str(cmd[0]) == str(service.exe_path):
                    cmd = [sys.executable, str(fake_script), *cmd[1:]]
                return original_run(cmd, *args, **kwargs)

            service = _TestService(
                exe_path=fake_script,
                model_path=model,
                codec_decoder="w384-48k",
                cache_dir=tdir / "cache",
            )
            server = ThreadingHTTPServer(("127.0.0.1", 0), srv._make_handler(service))
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv.subprocess.run = _patched_run
            try:
                service.start()
                thread.start()

                # 1. /health
                h = requests.get(f"{base}/health", timeout=5)
                self.assertEqual(h.status_code, 200)
                self.assertEqual(h.json()["engine"], "irodori-cpu")
                self.assertEqual(h.json()["device"], "cpu")

                # 2. Voice Caption synthesis (no worker restart)
                r_cap = requests.post(
                    f"{base}/v1/audio/speech",
                    json={"input": "こんにちは。", "voice": "none", "voice_caption": "穏やかな声", "seed": 42},
                    timeout=5,
                )
                self.assertEqual(r_cap.status_code, 200)
                self.assertEqual(r_cap.content[:4], b"RIFF")
                self.assertEqual(r_cap.headers.get("X-Speech-Seed"), "42")

                # 3. Unknown voice -> 404 (matches SpeechCppBackend re-upload path)
                r_unk = requests.post(
                    f"{base}/v1/audio/speech",
                    json={"input": "未知", "voice": "missing_voice"},
                    timeout=5,
                )
                self.assertEqual(r_unk.status_code, 404)

                # 4. Upload WAV twice -> second time must hit cache (voice_calls == 1)
                wav_bytes = _make_wav_bytes()
                u1 = requests.post(
                    f"{base}/speech/voices",
                    data={"name": "ref_wav_1", "task": "synthesis"},
                    files={"file": ("ref.wav", wav_bytes, "audio/wav")},
                    timeout=5,
                )
                self.assertEqual(u1.status_code, 200)
                self.assertFalse(u1.json()["cached"])

                u2 = requests.post(
                    f"{base}/speech/voices",
                    data={"name": "ref_wav_2", "task": "synthesis"},
                    files={"file": ("ref.wav", wav_bytes, "audio/wav")},
                    timeout=5,
                )
                self.assertEqual(u2.status_code, 200)
                self.assertTrue(u2.json()["cached"])

                counts = json.loads(counter.read_text("utf-8"))
                self.assertEqual(counts["voice_calls"], 1)

                # 5. Synthesize with WAV voice (restarts worker once with added voices)
                r_wav = requests.post(
                    f"{base}/v1/audio/speech",
                    json={"input": "参照音声テスト", "voice": "ref_wav_1", "instructions": "明るく"},
                    timeout=5,
                )
                self.assertEqual(r_wav.status_code, 200)
                self.assertEqual(r_wav.content[:4], b"RIFF")
                self.assertTrue(r_wav.headers.get("X-Speech-Seed", "").isdigit())

                # 6. Upload .voice.gguf directly
                gguf_bytes = b"GGUF" + b"\x01" * 48
                ug = requests.post(
                    f"{base}/speech/voices",
                    data={"name": "emb_1", "task": "synthesis"},
                    files={"file": ("speaker.voice.gguf", gguf_bytes, "application/octet-stream")},
                    timeout=5,
                )
                self.assertEqual(ug.status_code, 200)
                r_emb = requests.post(
                    f"{base}/v1/audio/speech",
                    json={"input": "埋め込みテスト", "voice": "emb_1"},
                    timeout=5,
                )
                self.assertEqual(r_emb.status_code, 200)
                self.assertEqual(r_emb.content[:4], b"RIFF")

                # 7. Shutdown terminates worker cleanly
                proc_before = service._proc
                self.assertIsNotNone(proc_before)
                rs = requests.post(f"{base}/shutdown", json={}, timeout=5)
                self.assertEqual(rs.status_code, 200)
                self.assertIsNone(service._proc)
                self.assertIsNotNone(proc_before.poll())
            finally:
                srv.subprocess.run = original_run
                service.shutdown()
                server.shutdown()
                server.server_close()


class HealthAndIntentRegressionTests(unittest.TestCase):
    def test_audiocpp_health_returns_false_on_connection_error(self):
        from unittest.mock import patch
        from kurisu_voice.backends.audiocpp import AudioCppBackend

        backend = AudioCppBackend("http://127.0.0.1:18091/v1/audio/speech", "irodori-500m-v3-q8")
        with patch("kurisu_voice.backends.audiocpp.requests.get", side_effect=requests.ConnectionError("refused")):
            self.assertFalse(backend.health())

    def test_api_health_omitted_engine_falls_back_to_running_pdd_and_explicit_returns_503(self):
        import urllib.error
        import urllib.request
        from unittest.mock import patch
        import kurisu_voice_api as api

        server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get_json(path):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": f"127.0.0.1:{port}"})
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        def fake_engine(profile_name=None, voice_id=None, speaker_tag_policy="profile", engine_name="standard"):
            class _FakeBackend:
                def health(self):
                    return engine_name == "v5_pdd4_gpu"
            class _FakeEngine:
                backend = _FakeBackend()
            return "default", _FakeEngine()

        try:
            with patch.object(api.STATE, "api", {"port": port, "max_input_chars": 4000}), \
                 patch.object(api.STATE, "engine", side_effect=fake_engine):
                code_omitted, body_omitted = get_json("/health")
                self.assertEqual(code_omitted, 200)
                self.assertEqual(body_omitted["engine"], "v5_pdd4_gpu")
                self.assertTrue(body_omitted["backend_ready"])

                code_std, body_std = get_json("/health?engine=standard")
                self.assertEqual(code_std, 503)
                self.assertEqual(body_std["engine"], "standard")
                self.assertFalse(body_std["backend_ready"])

                code_pdd, body_pdd = get_json("/health?engine=v5_pdd4_gpu")
                self.assertEqual(code_pdd, 200)
                self.assertEqual(body_pdd["engine"], "v5_pdd4_gpu")
        finally:
            server.shutdown()
            server.server_close()

    def test_standard_voices_includes_voice_caption_default_narrator(self):
        from kurisu_voice.standard_voices import StandardVoiceRegistry

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config" / "voices.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({
                "version": 1,
                "voices": [{
                    "id": "default-narrator",
                    "name": "デフォルト（落ち着いた女性）",
                    "managed_by": "irodori-voice-reader",
                    "voice_caption": "落ち着いた女性ナレーター",
                    "enabled": True,
                }],
                "disabled_auto_voices": [],
            }, ensure_ascii=False), encoding="utf-8")
            registry = StandardVoiceRegistry(root, cfg)
            voices = registry.list(engine_name="standard")
            self.assertEqual(len(voices), 1)
            self.assertEqual(voices[0]["id"], "default-narrator")
            self.assertEqual(voices[0]["type"], "voice_caption")
            self.assertFalse(voices[0]["tts_supported"])
            self.assertTrue(voices[0]["fileExists"])

    def test_native_host_intent_recovery_vs_fresh_race_guard(self):
        import time
        from unittest.mock import patch

        native_host_dir = API_ROOT.parent / "native-host"
        sys.path.insert(0, str(native_host_dir))
        try:
            import irodori_native_host as nh
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "config").mkdir()
                (root / "logs").mkdir()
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
                    "v5_pdd_host": "127.0.0.1",
                    "v5_pdd4_gpu_port": 18093,
                    "v5_pdd4_cpu_port": 18094,
                    "v5_pdd2_gpu_port": 18095,
                    "v5_pdd2_cpu_port": 18096,
                    "startup_timeout_seconds": 10.0,
                    "startup_poll_interval_seconds": 0.25,
                }
                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), \
                     patch.object(nh, "_http_health", return_value={"running": False, "health": None}), \
                     patch.object(nh, "_process_status", return_value=(False, None)), \
                     patch.object(nh, "_check_engine_installed", return_value=(True, None)), \
                     patch.object(nh, "_launch_script_async", return_value={"state": "running", "pid": 9999}) as launch_mock:
                    # 1. Stale "ready" (no updated_epoch) must NOT block extension_initialize
                    nh._write_json_file(nh._engine_intent_path(), {
                        "layout": "unified", "state": "ready", "engine": "v5_pdd4_gpu", "request_token": "old-tok"
                    })
                    res_ready_old = nh._start_unified_engine_async_unlocked(config, "standard", reason="extension_initialize")
                    self.assertTrue(res_ready_old["ok"])

                    # 2. Orphaned "starting" with dead PID must NOT block extension_initialize
                    nh._write_json_file(nh._engine_intent_path(), {
                        "layout": "unified", "state": "starting", "engine": "v5_pdd4_gpu",
                        "request_token": "dead-tok", "startup_pid": 123456, "updated_epoch": time.time(),
                    })
                    res_dead_pid = nh._start_unified_engine_async_unlocked(config, "standard", reason="extension_initialize")
                    self.assertTrue(res_dead_pid["ok"])
                    self.assertEqual(launch_mock.call_count, 2)

                    # 3. Very recent "ready" (within 5s) MUST still ignore stale extension_initialize
                    nh._write_json_file(nh._engine_intent_path(), {
                        "layout": "unified", "state": "ready", "engine": "v5_pdd4_gpu",
                        "request_token": "fresh-tok", "updated_epoch": time.time(),
                    })
                    with self.assertRaises(RuntimeError) as ctx:
                        nh._start_unified_engine_async_unlocked(config, "standard", reason="extension_initialize")
                    self.assertIn("古いengine起動要求", str(ctx.exception))
        finally:
            if str(native_host_dir) in sys.path:
                sys.path.remove(str(native_host_dir))

    def test_uninstalled_engine_rejected_nondestructively_with_friendly_message(self):
        from unittest.mock import patch

        native_host_dir = API_ROOT.parent / "native-host"
        sys.path.insert(0, str(native_host_dir))
        try:
            import irodori_native_host as nh
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "config").mkdir()
                (root / "logs").mkdir()
                cpu_exe = root / "irodori-cpu" / "irodori-cpu.exe"
                cpu_exe.parent.mkdir(parents=True)
                cpu_exe.write_bytes(b"stub")
                pdd4_model = root / "models" / "gguf" / "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf"
                pdd4_model.parent.mkdir(parents=True)
                pdd4_model.write_bytes(b"stub")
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
                    "v5_sref_executable": str(root / "speech-cpp" / "bin" / "speech.exe"),
                    "v5_sref_model": str(root / "models" / "gguf" / "Irodori-TTS-1.3B-sref-v5-Q8_0.gguf"),
                    "v5_pdd_executable": str(root / "speech-cpp-v0.19.0" / "bin" / "speech.exe"),
                    "v5_pdd_cpu_executable": str(cpu_exe),
                    "v5_pdd4_model": str(pdd4_model),
                    "v5_pdd2_model": str(root / "models" / "gguf" / "Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf"),
                    "v5_pdd_host": "127.0.0.1",
                    "v5_pdd4_gpu_port": 18093,
                    "v5_pdd4_cpu_port": 18094,
                    "v5_pdd2_gpu_port": 18095,
                    "v5_pdd2_cpu_port": 18096,
                    "startup_timeout_seconds": 10.0,
                    "startup_poll_interval_seconds": 0.25,
                }
                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), \
                     patch.object(nh, "_http_health", return_value={"running": False, "health": None}), \
                     patch.object(nh, "_stop_backend_group_unlocked") as stop_mock, \
                     patch.object(nh, "_launch_script_async") as launch_mock:
                    sel_before = {"layout": "unified", "engine": "v5_pdd4_cpu", "request_token": "keep"}
                    intent_before = {"layout": "unified", "state": "ready", "engine": "v5_pdd4_cpu", "request_token": "keep"}
                    nh._write_json_file(nh._selected_engine_path(), sel_before)
                    nh._write_json_file(nh._engine_intent_path(), intent_before)

                    with self.assertRaises(ValueError) as ctx:
                        nh.handle({"command": "switch_engine_async", "engine": "v5_sref"}, config)
                    msg = str(ctx.exception)
                    self.assertIn("未ダウンロード（未導入）", msg)
                    self.assertNotIn("speech.exe", msg)
                    self.assertNotIn("\\", msg)
                    stop_mock.assert_not_called()
                    launch_mock.assert_not_called()
                    self.assertEqual(nh._read_json_file(nh._selected_engine_path()), sel_before)
                    self.assertEqual(nh._read_json_file(nh._engine_intent_path()), intent_before)

                    sref_health = nh.engine_health(config, "v5_sref")
                    self.assertFalse(sref_health["installed"])
                    self.assertIsNone(sref_health["error"])
                    self.assertIn("未ダウンロード（未導入）", sref_health["installError"])

                    cpu_health = nh.engine_health(config, "v5_pdd4_cpu")
                    self.assertTrue(cpu_health["installed"])
                    self.assertIsNone(cpu_health["error"])
                    self.assertIsNone(cpu_health["installError"])
        finally:
            if str(native_host_dir) in sys.path:
                sys.path.remove(str(native_host_dir))

    def test_startup_clears_stale_failed_state_and_normalizes_launch_complete(self):
        import time
        from unittest.mock import patch

        native_host_dir = API_ROOT.parent / "native-host"
        sys.path.insert(0, str(native_host_dir))
        try:
            import irodori_native_host as nh
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "config").mkdir()
                (root / "logs").mkdir()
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
                    "v5_pdd_host": "127.0.0.1",
                    "v5_pdd4_gpu_port": 18093,
                    "v5_pdd4_cpu_port": 18094,
                    "v5_pdd2_gpu_port": 18095,
                    "v5_pdd2_cpu_port": 18096,
                    "startup_timeout_seconds": 10.0,
                    "startup_poll_interval_seconds": 0.25,
                }
                observed = {}

                def fake_stop(cfg, grp):
                    observed["intent"] = nh._read_json_file(nh._engine_intent_path())
                    observed["async"] = nh._read_json_file(nh._async_state_path("standard"))

                def fake_health(url):
                    return {"running": "18093" in url, "health": {"status": "ok"} if "18093" in url else None}

                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), \
                     patch.object(nh, "_check_engine_installed", return_value=(True, None)), \
                     patch.object(nh, "_http_health", side_effect=fake_health), \
                     patch.object(nh, "_stop_backend_group_unlocked", side_effect=fake_stop), \
                     patch.object(nh, "_launch_script_async", return_value={"state": "launch_complete", "pid": 5555}):
                    nh._write_json_file(nh._async_state_path("standard"), {
                        "state": "failed", "engine": "standard", "error": "old fail"
                    })
                    res = nh._start_unified_engine_async_unlocked(config, "v5_pdd4_cpu", request_token="tok-cpu", reason="engine_switch")
                    self.assertTrue(res["ok"])
                    self.assertEqual(observed["intent"]["state"], "starting")
                    self.assertEqual(observed["intent"]["engine"], "v5_pdd4_cpu")
                    self.assertIsNone(observed["async"])

                with patch.object(nh, "_native_log_dir", return_value=root / "logs"), \
                     patch.object(nh, "_check_engine_installed", return_value=(True, None)), \
                     patch.object(nh, "_http_health", return_value={"running": False, "health": None}):
                    nh._write_json_file(nh._selected_engine_path(), {"layout": "unified", "engine": "v5_pdd4_cpu"})
                    nh._write_json_file(nh._engine_intent_path(), {
                        "layout": "unified", "state": "starting", "engine": "v5_pdd4_cpu",
                        "request_token": "tok-cpu", "updated_epoch": time.time(),
                    })
                    nh._write_json_file(nh._async_state_path("standard"), {
                        "state": "launch_complete", "engine": "standard", "pid": 5555
                    })
                    st = nh.handle({"command": "status", "engine": "v5_pdd4_cpu"}, config)
                    self.assertTrue(st["engineTransition"])
                    self.assertEqual(st["startupState"], "running")
                    self.assertIsNone(st["startupError"])
        finally:
            if str(native_host_dir) in sys.path:
                sys.path.remove(str(native_host_dir))

    def test_sref_auto_drops_voice_stable_for_unmodified_speech_cpp(self):
        from http.server import BaseHTTPRequestHandler
        from kurisu_voice.backends import speech_cpp

        received = []
        wav_bytes = _make_wav_bytes()

        class _StrictSrefHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append(payload)
                if "voice_stable" in payload:
                    body = json.dumps({"error": {"message": "Unrecognized request argument supplied: voice_stable."}}).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(wav_bytes)))
                self.end_headers()
                self.wfile.write(wav_bytes)

        server = ThreadingHTTPServer(("127.0.0.1", 0), _StrictSrefHandler)
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/audio/speech"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            backend = speech_cpp.SpeechCppBackend(url, mode="v5_sref", voice_stable=True)
            out1 = backend.synthesize_chunk("テスト", options={"sref": "sref:9001"})
            out2 = backend.synthesize_chunk("テスト2", options={"sref": "sref:9001"})
            self.assertEqual(out1[:4], b"RIFF")
            self.assertEqual(out2[:4], b"RIFF")
            self.assertEqual(len(received), 3)
            self.assertIn("voice_stable", received[0])
            self.assertNotIn("voice_stable", received[1])
            self.assertNotIn("voice_stable", received[2])
        finally:
            with speech_cpp._UNSUPPORTED_VOICE_STABLE_LOCK:
                speech_cpp._UNSUPPORTED_VOICE_STABLE_URLS.discard(url)
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
