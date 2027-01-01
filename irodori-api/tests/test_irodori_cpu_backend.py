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


if __name__ == "__main__":
    unittest.main()
