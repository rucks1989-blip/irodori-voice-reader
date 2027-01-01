import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from kurisu_voice import KurisuVoice
from kurisu_voice.backends import AudioCppBackend, SpeechCppBackend
from kurisu_voice.backends.speech_cpp import VALID_CODEC_DECODERS, normalize_sref_expression, normalize_voice_caption
from kurisu_voice.backends.standard_audiocpp import StandardAudioCppBackend
from kurisu_voice.profiles import load_profiles, profile_from_config
from kurisu_voice.speakers import clear_speaker_cache
from kurisu_voice.stable_trace import collect_trace, stable_trace_path, trace_offset
from kurisu_voice.voices import VoiceRegistry
from kurisu_voice.standard_voices import StandardVoiceRegistry

# Redirected Windows logs can inherit a non-Unicode encoding. Diagnostics must
# never turn a successful synthesis into HTTP 400 through UnicodeEncodeError.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf8", errors="backslashreplace")


ROOT = Path(__file__).resolve().parent


def runtime_setting(name, default):
    # An installed environment must never inherit another installation's paths,
    # ports, voice storage or backend URL through global IRODORI_* variables.
    isolated = (ROOT.parent / "chrome-identity.json").is_file() and (ROOT.parent / ".ivr-install.json").is_file()
    return default if isolated else os.environ.get(name, default)

CONFIG_PATH = Path(runtime_setting("IRODORI_VOICE_CONFIG", str(ROOT / "config" / "config.json")))
STABLE_CONFIG_PATH = Path(runtime_setting("IRODORI_STABLE_VOICE_CONFIG", str(ROOT / "config" / "config.voice_stable.json")))
V5_SREF_CONFIG_PATH = Path(runtime_setting("IRODORI_V5_SREF_CONFIG", str(ROOT / "config" / "config.v5_sref.json")))
V5_PDD_CONFIG_PATH = Path(runtime_setting("IRODORI_V5_PDD_CONFIG", str(ROOT / "config" / "config.v5_pdd.json")))
CONFIG_EXAMPLE_PATH = ROOT / "config" / "config.example.json"
PROFILES_PATH = ROOT / "config" / "chunk_profiles.json"
API_CONFIG_PATH = Path(runtime_setting("IRODORI_API_CONFIG", str(ROOT / "config" / "api.json")))
VOICES_CONFIG_PATH = Path(runtime_setting("IRODORI_VOICES_CONFIG", str(ROOT / "config" / "voices.json")))
PID_PATH = Path(runtime_setting("IRODORI_API_PID", str(ROOT / "logs" / "kurisu_voice_api" / "server.pid")))
SYNTHESIS_LOCK = threading.Lock()
API_STOPPING = threading.Event()
STATE_LOCK = threading.RLock()
ENGINE_ALIASES = {
    "normal": "standard",
    "default": "standard",
    "standard": "standard",
    "stable": "voice_stable",
    "safe": "voice_stable",
    "voice_stable": "voice_stable",
    "voice-stable": "voice_stable",
    "v5_sref": "v5_sref",
    "v5-sref": "v5_sref",
    "v5": "v5_sref",
    "sref": "v5_sref",
    "v5_sref_stable": "v5_sref_stable",
    "v5-sref-stable": "v5_sref_stable",
    "v5_stable": "v5_sref_stable",
    "v5-stable": "v5_sref_stable",
    "v5_pdd4_gpu": "v5_pdd4_gpu",
    "v5-pdd4-gpu": "v5_pdd4_gpu",
    "v5_pdd4": "v5_pdd4_gpu",
    "v5-pdd4": "v5_pdd4_gpu",
    "pdd4": "v5_pdd4_gpu",
    "pdd4_gpu": "v5_pdd4_gpu",
    "v5_pdd4_cpu": "v5_pdd4_cpu",
    "v5-pdd4-cpu": "v5_pdd4_cpu",
    "pdd4_cpu": "v5_pdd4_cpu",
    "v5_pdd2_gpu": "v5_pdd2_gpu",
    "v5-pdd2-gpu": "v5_pdd2_gpu",
    "v5_pdd2": "v5_pdd2_gpu",
    "v5-pdd2": "v5_pdd2_gpu",
    "pdd2": "v5_pdd2_gpu",
    "pdd2_gpu": "v5_pdd2_gpu",
    "v5_pdd2_cpu": "v5_pdd2_cpu",
    "v5-pdd2-cpu": "v5_pdd2_cpu",
    "pdd2_cpu": "v5_pdd2_cpu",
}
ENGINE_LABELS = {
    "standard": "v3 (通常)",
    "voice_stable": "v3 (声質安定)",
    "v5_sref": "v5-sref (通常)",
    "v5_sref_stable": "v5-sref (声質安定)",
    "v5_pdd4_gpu": "v5-pdd4 (GPU)",
    "v5_pdd4_cpu": "v5-pdd4 (CPU)",
    "v5_pdd2_gpu": "v5-pdd2 (GPU)",
    "v5_pdd2_cpu": "v5-pdd2 (CPU)",
}
def default_pdd_codec_decoder(engine_name, runtime=None, config=None):
    runtime = runtime or {}
    config = config or {}
    device_default = "w384-48k" if engine_name in V5_PDD_CPU_ENGINES else "w768-48k"
    raw = str(runtime.get("v5_pdd_codec_decoder") or config.get("irodori_v5_pdd_codec_decoder") or "").strip()
    if not raw or raw.lower() == "auto":
        return device_default
    if raw not in VALID_CODEC_DECODERS:
        raise ValueError(f"未対応の codec_decoder です: {raw}（対応: {', '.join(VALID_CODEC_DECODERS)}）")
    return raw


def _parse_optional_pdd_codec_decoder(payload):
    raw = payload.get("codec_decoder") if "codec_decoder" in payload else payload.get("codecDecoder")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.lower() == "auto":
        return None
    if text not in VALID_CODEC_DECODERS:
        raise ValueError(f"未対応の codec_decoder です: {text}（対応: {', '.join(VALID_CODEC_DECODERS)}）")
    return text


V5_SREF_ENGINES = {"v5_sref", "v5_sref_stable"}
V5_PDD4_ENGINES = {"v5_pdd4_gpu", "v5_pdd4_cpu"}
V5_PDD2_ENGINES = {"v5_pdd2_gpu", "v5_pdd2_cpu"}
V5_PDD_ENGINES = V5_PDD4_ENGINES | V5_PDD2_ENGINES
V5_PDD_CPU_ENGINES = {"v5_pdd4_cpu", "v5_pdd2_cpu"}
V5_SPEECH_CPP_ENGINES = V5_SREF_ENGINES | V5_PDD_ENGINES
TRUSTED_CHROME_EXTENSION_ID = "aeaichhflmacmifblidbpojgfemjijlb"
_identity_path = ROOT.parent / "chrome-identity.json"
if (ROOT.parent / ".ivr-install.json").is_file() and _identity_path.is_file():
    _identity = json.loads(_identity_path.read_text(encoding="utf8"))
    _extension_id = str(_identity.get("extensionId", ""))
    if not re.fullmatch(r"[a-p]{32}", _extension_id):
        raise ValueError("独立環境のChrome識別情報が不正です。")
    TRUSTED_CHROME_EXTENSION_ID = _extension_id
TRUSTED_CHROME_ORIGIN = f"chrome-extension://{TRUSTED_CHROME_EXTENSION_ID}"


def trusted_extension_origin(origin):
    value = str(origin or "").strip()
    if value == TRUSTED_CHROME_ORIGIN:
        return True
    # Firefox assigns a per-profile UUID as a moz-extension origin. The UUID
    # has no path/port and cannot be forged by an ordinary web page.
    return bool(re.fullmatch(r"moz-extension://[0-9a-f-]{16,64}", value, re.IGNORECASE))


def _read_json(path, fallback=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {} if fallback is None else fallback


def _resolve(value):
    path = Path(str(value or "")).expanduser()
    return str((ROOT / path).resolve()) if value and not path.is_absolute() else str(path)


def normalize_engine(value="standard"):
    key = str(value or "standard").strip().lower().replace(" ", "_")
    try:
        return ENGINE_ALIASES[key]
    except KeyError as exc:
        raise ValueError("未対応の生成エンジンです。") from exc


class State:
    def __init__(self):
        self.reload()

    def reload(self):
        with STATE_LOCK:
            example = _read_json(CONFIG_EXAMPLE_PATH)
            standard = dict(example, **_read_json(CONFIG_PATH))
            stable = dict(example, **_read_json(STABLE_CONFIG_PATH))
            runtime = _read_json(ROOT / "config" / "runtime.json")
            v5_host = str(runtime.get("v5_sref_host") or "127.0.0.1")
            v5_port = int(runtime.get("v5_sref_port") or 18092)
            v5_defaults = {
                "irodori_v5_sref_api_url": f"http://{v5_host}:{v5_port}/v1/audio/speech",
                "irodori_v5_sref_model": Path(str(runtime.get("v5_sref_model") or "Irodori-TTS-1.3B-sref-v5-Q8_0.gguf")).name,
                "irodori_v5_sref_duration_scale": 1.05,
                "irodori_v5_sref_num_steps": 40,
                "chunk_profile_name": standard.get("chunk_profile_name") or "標準250文字",
            }
            v5_cfg = dict(v5_defaults, **_read_json(V5_SREF_CONFIG_PATH))
            v5_stable_cfg = dict(v5_cfg, voice_stable=True)
            pdd_host = str(runtime.get("v5_pdd_host") or "127.0.0.1")
            pdd_defaults = {
                "irodori_v5_pdd4_gpu_api_url": f"http://{pdd_host}:{int(runtime.get('v5_pdd4_gpu_port') or 18093)}/v1/audio/speech",
                "irodori_v5_pdd4_cpu_api_url": f"http://{pdd_host}:{int(runtime.get('v5_pdd4_cpu_port') or 18094)}/v1/audio/speech",
                "irodori_v5_pdd2_gpu_api_url": f"http://{pdd_host}:{int(runtime.get('v5_pdd2_gpu_port') or 18095)}/v1/audio/speech",
                "irodori_v5_pdd2_cpu_api_url": f"http://{pdd_host}:{int(runtime.get('v5_pdd2_cpu_port') or 18096)}/v1/audio/speech",
                "irodori_v5_pdd4_model": Path(str(runtime.get("v5_pdd4_model") or "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf")).name,
                "irodori_v5_pdd2_model": Path(str(runtime.get("v5_pdd2_model") or "Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf")).name,
                "irodori_v5_pdd_duration_scale": 1.05,
                "irodori_v5_pdd_codec_decoder": str(runtime.get("v5_pdd_codec_decoder") or "w384-48k"),
                "chunk_profile_name": standard.get("chunk_profile_name") or "標準250文字",
            }
            pdd_cfg = dict(pdd_defaults, **_read_json(V5_PDD_CONFIG_PATH))
            self.runtime = runtime
            self.engine_configs = {
                "standard": standard,
                "voice_stable": stable,
                "v5_sref": v5_cfg,
                "v5_sref_stable": v5_stable_cfg,
                "v5_pdd4_gpu": dict(pdd_cfg),
                "v5_pdd4_cpu": dict(pdd_cfg),
                "v5_pdd2_gpu": dict(pdd_cfg),
                "v5_pdd2_cpu": dict(pdd_cfg),
            }
            # Keep the historical attribute for callers that only inspect the
            # default/normal configuration.  Requests select the mode below.
            self.config = standard
            self.profiles = load_profiles(PROFILES_PATH)
            self.api = {
                "host": "127.0.0.1",
                "port": int(runtime_setting("IRODORI_API_PORT", "8765")),
                "max_input_chars": 20000,
            }
            self.api.update(_read_json(API_CONFIG_PATH))
            # Local-only is a design invariant, not a user-overridable convenience.
            self.api["host"] = "127.0.0.1"
            self.api["port"] = int(runtime_setting("IRODORI_API_PORT", str(self.api["port"])))
            clear_speaker_cache()
            self.voices = VoiceRegistry(ROOT, VOICES_CONFIG_PATH)
            self.standard_voices = StandardVoiceRegistry(ROOT, VOICES_CONFIG_PATH)
            self.device = self._device_name()

    @staticmethod
    def _device_name():
        runtime = _read_json(ROOT / "config" / "runtime.json")
        server = Path(runtime.get("audio_cpp_shared_config") or "config/audio_cpp_server.shared.json")
        backend = _read_json(server if server.is_absolute() else ROOT / server).get("backend")
        if backend == "cpu":
            return "CPU"
        if backend != "cuda":
            return "実行方式未確認"
        try:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=3, check=True,
            )
            return result.stdout.splitlines()[0].strip() or "GPU名を確認できません"
        except Exception:
            return "GPU名を確認できません"

    def device_for_engine(self, engine_name):
        engine_name = normalize_engine(engine_name)
        if engine_name in V5_PDD_CPU_ENGINES:
            return "CPU"
        if engine_name in V5_SPEECH_CPP_ENGINES:
            if engine_name in V5_SREF_ENGINES:
                owner_path = ROOT / "logs" / "speech_v5_sref" / "server.owner.json"
            else:
                owner_path = ROOT / "logs" / "speech_v5_pdd" / engine_name / "server.owner.json"
            owner = _read_json(owner_path)
            device_name = str(owner.get("deviceName") or "").strip()
            if device_name:
                return device_name
            if str(owner.get("deviceKind") or "").strip().lower() == "cpu" or str(owner.get("device") or "").strip().lower() == "cpu":
                return "CPU"
        return self.device

    def profile(self, name=None, engine_name="standard"):
        engine_name = normalize_engine(engine_name)
        config = self.engine_configs[engine_name]
        selected = str(name or config.get("chunk_profile_name") or "標準250文字")
        if selected not in self.profiles:
            raise KeyError(f"分割プロファイルが見つかりません: {selected}")
        profile = dict(self.profiles[selected])
        # The currently selected profile settings saved by the UI take precedence.
        if selected == str(config.get("chunk_profile_name") or ""):
            profile.update(profile_from_config(config))
        profile["speaker_voice_dir"] = _resolve(profile.get("speaker_voice_dir") or "speaker_voice_refs")
        default_voice = config.get("irodori_audiocpp_voice_ref_path", "")
        profile["default_voice_path"] = _resolve(default_voice) if default_voice else ""
        if engine_name in V5_PDD_ENGINES:
            profile["split_strategy"] = "v5_pdd"
            default_pdd_chars = 80 if engine_name in V5_PDD_CPU_ENGINES else 240
            cfg_key = "chunk_target_chars_cpu" if engine_name in V5_PDD_CPU_ENGINES else "chunk_target_chars"
            profile["target_chars"] = int(config.get(cfg_key) or default_pdd_chars)
            profile["storyteller_target_chars"] = profile["target_chars"]
            profile["hard_max_chars"] = profile["target_chars"]
        elif engine_name in V5_SREF_ENGINES:
            profile["split_strategy"] = "v5_sref"
            profile["target_chars"] = int(config.get("chunk_target_chars") or 240)
            profile["storyteller_target_chars"] = profile["target_chars"]
            profile["hard_max_chars"] = profile["target_chars"]
        else:
            profile["split_strategy"] = "v3"
        return selected, profile

    def engine(self, profile_name=None, voice_id=None, speaker_tag_policy="profile", engine_name="standard"):
        engine_name = normalize_engine(engine_name)
        is_v5_sref = engine_name in V5_SREF_ENGINES
        is_v5_pdd = engine_name in V5_PDD_ENGINES
        capability_path = ROOT / "config" / "capabilities.json"
        if engine_name == "voice_stable" and capability_path.is_file():
            if not json.loads(capability_path.read_text(encoding="utf8")).get("voice_stable", False):
                raise ValueError("声質安定版はインストールされていないため、現在使用できません。")
        config = self.engine_configs[engine_name]
        selected, profile = self.profile(profile_name, engine_name)
        if speaker_tag_policy == "preserve":
            # Firefox already applied its registered-only character mapping.
            # Keep every other 【...】 literal for this request only.
            profile["speaker_switch_enabled"] = False
        profile["speaker_tag_policy"] = speaker_tag_policy
        if voice_id:
            registry = self.standard_voices if engine_name == "standard" else self.voices
            voice = registry.get(voice_id)
            if voice["type"] == "safetensors":
                raise ValueError("このVoice形式は現在のバックエンドでは直接利用できません。")
            if voice["type"] == "sref":
                if not is_v5_sref:
                    raise ValueError("sref Voiceはv5-srefエンジン専用です。生成エンジンをv5-srefへ切り替えてください。")
                profile["default_sref"] = voice["sref"]
                profile["default_voice_caption"] = ""
                profile["default_voice_path"] = ""
                profile["default_speaker_embedding_path"] = ""
            elif voice["type"] == "voice_caption":
                if not is_v5_pdd:
                    raise ValueError("Voice Captionはv5-pdd4 / v5-pdd2エンジン専用です。生成エンジンをv5-pdd4またはv5-pdd2へ切り替えてください。")
                profile["default_voice_caption"] = voice["voice_caption"]
                profile["default_sref"] = ""
                profile["default_voice_path"] = ""
                profile["default_speaker_embedding_path"] = ""
            else:
                profile["default_sref"] = ""
                profile["default_voice_caption"] = ""
                profile["default_voice_path"] = voice["path"] if voice["type"] == "reference_wav" else ""
                profile["default_speaker_embedding_path"] = voice["path"] if voice["type"] == "speaker_embedding" else ""
        if is_v5_sref:
            v5_url = runtime_setting(
                "IRODORI_V5_SREF_API_URL",
                config.get("irodori_v5_sref_api_url", "http://127.0.0.1:18092/v1/audio/speech"),
            )
            speech_bin = _resolve(self.runtime.get("v5_sref_executable") or "speech-cpp/bin/speech.exe")
            model_path = _resolve(self.runtime.get("v5_sref_model") or "models/gguf/Irodori-TTS-1.3B-sref-v5-Q8_0.gguf")
            backend = SpeechCppBackend(
                v5_url,
                speech_bin=speech_bin,
                model_path=model_path,
                mode="v5_sref",
                voice_stable=(engine_name == "v5_sref_stable"),
                duration_scale=config.get("irodori_v5_sref_duration_scale", 1.05),
                num_steps=config.get("irodori_v5_sref_num_steps", 40),
                cache_dir=ROOT / "cache" / "voice_gguf",
                request_options=config.get("irodori_v5_sref_request_options", {}),
            )
            return selected, KurisuVoice(ROOT, profile, backend)
        if is_v5_pdd:
            default_ports = {
                "v5_pdd4_gpu": 18093,
                "v5_pdd4_cpu": 18094,
                "v5_pdd2_gpu": 18095,
                "v5_pdd2_cpu": 18096,
            }
            pdd_url = runtime_setting(
                f"IRODORI_{engine_name.upper()}_API_URL",
                config.get(f"irodori_{engine_name}_api_url", f"http://127.0.0.1:{default_ports[engine_name]}/v1/audio/speech"),
            )
            speech_bin = _resolve(self.runtime.get("v5_pdd_executable") or "speech-cpp-v0.19.0/bin/speech.exe")
            is_pdd4 = engine_name in V5_PDD4_ENGINES
            model_key = "v5_pdd4_model" if is_pdd4 else "v5_pdd2_model"
            default_model = (
                "models/gguf/Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf"
                if is_pdd4
                else "models/gguf/Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf"
            )
            model_path = _resolve(self.runtime.get(model_key) or default_model)
            codec_decoder = default_pdd_codec_decoder(engine_name, self.runtime, config)
            backend = SpeechCppBackend(
                pdd_url,
                speech_bin=speech_bin,
                model_path=model_path,
                mode="v5_pdd",
                codec_decoder=codec_decoder,
                duration_scale=config.get("irodori_v5_pdd_duration_scale", 1.05),
                cache_dir=ROOT / "cache" / "voice_gguf",
                request_options=config.get("irodori_v5_pdd_request_options", {}),
                auto_split_multi_sentence=config.get("irodori_v5_pdd_auto_split_multi_sentence", True),
                auto_clean_ref_wav=config.get("irodori_v5_pdd_auto_clean_ref_wav", True),
                sentence_pause_sec=config.get("irodori_v5_pdd_sentence_pause_sec", 0.22),
                peak_headroom_db=config.get("irodori_v5_pdd_peak_headroom_db", -1.0),
            )
            return selected, KurisuVoice(ROOT, profile, backend)
        backend_class = StandardAudioCppBackend if engine_name == "standard" else AudioCppBackend
        reference_options = {"reference_root": ROOT, "reference_cache_dir": self.standard_voices.reference_cache_dir} if engine_name == "standard" else {}
        backend = backend_class(
            runtime_setting("IRODORI_AUDIO_CPP_API_URL", config.get("irodori_audiocpp_api_url", "http://127.0.0.1:8091/v1/audio/speech")),
            config.get("irodori_audiocpp_model", "irodori-500m-v3-q8"),
            config.get("irodori_audiocpp_num_steps", 40),
            config.get("irodori_audiocpp_seed", 1234),
            request_options=config.get("irodori_audiocpp_request_options", {}),
            **reference_options,
        )
        return selected, KurisuVoice(ROOT, profile, backend)

    def model(self, engine_name="standard"):
        engine_name = normalize_engine(engine_name)
        config = self.engine_configs[engine_name]
        if engine_name in V5_PDD4_ENGINES:
            return config.get("irodori_v5_pdd4_model", "Irodori-TTS-1.3B-PDD-4step-v5-Q8_0.gguf")
        if engine_name in V5_PDD2_ENGINES:
            return config.get("irodori_v5_pdd2_model", "Irodori-TTS-1.3B-PDD-2step-v5-Q8_0.gguf")
        if engine_name in V5_SREF_ENGINES:
            return config.get("irodori_v5_sref_model", "Irodori-TTS-1.3B-sref-v5-Q8_0.gguf")
        return config.get("irodori_audiocpp_model", "irodori-500m-v3-q8")


STATE = State()


def api_capabilities():
    return {"protocol": "irodori_voice", "shutdown_path": "/shutdown", "voice_registration": True,
            "voice_paths": {"state": "/voices/state", "import": "/voices/import", "update": "/voices/update", "delete": "/voices/delete"}}


def stop_api(handler):
    """Stop the existing API and its existing backend, not a model-only service."""
    if API_STOPPING.is_set():
        handler._send_json(409, {"error": "API shutdown is already in progress."})
        return
    API_STOPPING.set()
    try:
        with SYNTHESIS_LOCK:
            for stop_script_key, default_script in (
                ("v5_sref_stop_script", "stop_speech_v5_sref.ps1"),
                ("v5_pdd_stop_script", "stop_speech_v5_pdd.ps1"),
            ):
                stop_path = ROOT / str(STATE.runtime.get(stop_script_key) or default_script)
                if stop_path.is_file():
                    subprocess.run(
                        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(stop_path)],
                        cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
                    )
            bases = {
                runtime_setting("IRODORI_AUDIO_CPP_API_URL", STATE.engine_configs[name].get("irodori_audiocpp_api_url", "http://127.0.0.1:8091/v1/audio/speech")).split("/v1/", 1)[0].rstrip("/")
                for name in ("standard", "voice_stable")
                if name in STATE.engine_configs
            }
            for base in bases:
                try:
                    response = requests.post(base + "/shutdown", json={}, timeout=15)
                    response.raise_for_status()
                except requests.exceptions.Timeout:
                    raise
                except requests.exceptions.ConnectionError:
                    try:
                        requests.get(base + "/health", timeout=1)
                    except requests.exceptions.Timeout:
                        raise
                    except requests.exceptions.ConnectionError:
                        continue
                    raise
            deadline = time.monotonic() + 600
            for base in bases:
                while True:
                    try:
                        requests.get(base + "/health", timeout=1)
                    except requests.exceptions.Timeout:
                        pass
                    except requests.exceptions.ConnectionError:
                        break
                    if time.monotonic() > deadline:
                        raise TimeoutError("The audio API has not finished shutting down.")
                    time.sleep(0.15)
    except Exception:
        API_STOPPING.clear()
        raise
    handler._send_json(200, {"status": "stopping"})
    threading.Thread(target=handler.server.shutdown, daemon=True).start()


def _voice_config():
    try:
        value = json.loads(VOICES_CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        value = {"version": 1, "voices": []}
    if not isinstance(value, dict) or not isinstance(value.get("voices", []), list) or not isinstance(value.get("disabled_auto_voices", []), list):
        raise ValueError("voices.jsonの形式が正しくありません。")
    value.setdefault("version", 1)
    value.setdefault("voices", [])
    value.setdefault("disabled_auto_voices", [])
    return value


def _save_voice_config(value):
    VOICES_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = VOICES_CONFIG_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, VOICES_CONFIG_PATH)
    STATE.reload()


def _voice_id(value, auto=False):
    text = str(value or "").strip()
    pattern = r"[0-9A-Za-z_\-\u3040-\u30ff\u3400-\u9fff]+" if auto else r"[0-9A-Za-z][0-9A-Za-z_-]{0,63}"
    if not re.fullmatch(pattern, text):
        raise ValueError("Voice IDの形式が正しくありません。英数字で始まる64文字以内の英数字・_・-を指定してください。")
    return text.casefold()


def voice_state():
    with STATE_LOCK:
        value = _voice_config()
        items = []
        for item in value["voices"]:
            if not isinstance(item, dict):
                continue
            if item.get("sref"):
                reference = str(item.get("sref") or "")
                kind = "sref"
                file_exists = True
            elif item.get("voice_caption"):
                reference = str(item.get("voice_caption") or "")
                kind = "voice_caption"
                file_exists = True
            else:
                reference = item.get("speaker_embedding") or item.get("reference_wav") or item.get("safetensors") or ""
                kind = "speaker_embedding" if item.get("speaker_embedding") else ("safetensors" if item.get("safetensors") else "reference_wav")
                file_exists = bool(reference and (ROOT / reference).resolve().is_file())
            items.append({"id": item.get("id", ""), "name": item.get("name", item.get("id", "")), "type": kind,
                          "enabled": item.get("enabled", True) is not False,
                          "reference": reference, "managed": item.get("managed_by") == "irodori-voice-reader", "fileExists": file_exists})
        return {"ok": True, "voices": items, "disabledAutoVoices": value["disabled_auto_voices"]}


def voice_change(action, message):
    """The former Voice-management operations, now inside this HTTP API."""
    with STATE_LOCK:
        value = _voice_config()
        if action == "delete" and message.get("restoreAuto"):
            value["disabled_auto_voices"] = []
            _save_voice_config(value)
            return {"ok": True}
        if action == "delete" and (message.get("source") == "auto" or message.get("disableAuto")):
            voice_id = _voice_id(message.get("id"), auto=True)
            value["disabled_auto_voices"] = list(dict.fromkeys([*value["disabled_auto_voices"], voice_id]))
            _save_voice_config(value)
            return {"ok": True, "deletedManagedFile": False}
        voice_id = _voice_id(message.get("id"))
        existing = next((item for item in value["voices"] if isinstance(item, dict) and str(item.get("id", "")).casefold() == voice_id), None)
        name = str(message.get("name") or voice_id).strip()
        if not name or len(name) > 256:
            raise ValueError("表示名は1文字以上256文字以下にしてください。")
        managed_root = Path(runtime_setting("IRODORI_VOICE_STORAGE", str(ROOT / "IrodoriVoiceReader/voices"))).resolve()
        folder = (managed_root / voice_id).resolve()
        if not folder.is_relative_to(managed_root):
            raise ValueError("Voice保存先が正しくありません。")
        if action == "import":
            kind = message.get("voiceType")
            if kind == "sref":
                sref_value = normalize_sref_expression(message.get("sref"))
                record = {"id": voice_id, "name": name, "managed_by": "irodori-voice-reader", "sref": sref_value}
                if existing is not None:
                    record["enabled"] = existing.get("enabled", True) is not False
                if existing is None:
                    value["voices"].append(record)
                else:
                    existing.clear()
                    existing.update(record)
                _save_voice_config(value)
                return {"ok": True, "voice": record}
            if kind == "voice_caption":
                caption_value = normalize_voice_caption(message.get("voice_caption") or message.get("voiceCaption"))
                record = {"id": voice_id, "name": name, "managed_by": "irodori-voice-reader", "voice_caption": caption_value}
                if existing is not None:
                    record["enabled"] = existing.get("enabled", True) is not False
                if existing is None:
                    value["voices"].append(record)
                else:
                    existing.clear()
                    existing.update(record)
                _save_voice_config(value)
                return {"ok": True, "voice": record}
            filename = str(message.get("fileName") or "").lower()
            if kind not in {"reference_wav", "speaker_embedding", "safetensors"}:
                raise ValueError("未対応のVoice形式です。")
            is_speaker = filename == "speaker.safetensors" or filename.endswith(".speaker.safetensors")
            if (kind == "reference_wav" and not filename.endswith(".wav")) or (kind == "speaker_embedding" and not is_speaker) or (kind == "safetensors" and (not filename.endswith(".safetensors") or is_speaker)):
                raise ValueError("選択ファイルとVoice形式が一致しません。")
            payload = base64.b64decode(str(message.get("dataBase64") or ""), validate=True)
            if not payload or len(payload) > 64 * 1024 * 1024:
                raise ValueError("音源ファイルは1バイト以上64MB以下にしてください。")
            if kind == "reference_wav" and (len(payload) < 44 or payload[:4] != b"RIFF" or payload[8:12] != b"WAVE"):
                raise ValueError("正常なWAVファイルを選択してください。")
            folder.mkdir(parents=True, exist_ok=True)
            file = folder / {"reference_wav": "reference.wav", "speaker_embedding": "speaker.safetensors", "safetensors": "model.safetensors"}[kind]
            temporary = file.with_suffix(file.suffix + ".tmp")
            temporary.write_bytes(payload)
            os.replace(temporary, file)
            reference = file.relative_to(ROOT).as_posix() if file.is_relative_to(ROOT) else str(file)
            record = {"id": voice_id, "name": name, "managed_by": "irodori-voice-reader", kind: reference}
            if existing is not None:
                record["enabled"] = existing.get("enabled", True) is not False
            if existing is None:
                value["voices"].append(record)
            else:
                existing.clear()
                existing.update(record)
            _save_voice_config(value)
            return {"ok": True, "voice": record}
        if existing is None:
            raise ValueError("Voice登録が見つかりません。")
        if action == "update":
            if "name" in message:
                existing["name"] = name
            if "sref" in message and existing.get("sref") is not None:
                existing["sref"] = normalize_sref_expression(message.get("sref"))
            if ("voice_caption" in message or "voiceCaption" in message) and existing.get("voice_caption") is not None:
                existing["voice_caption"] = normalize_voice_caption(message.get("voice_caption") if "voice_caption" in message else message.get("voiceCaption"))
            if "enabled" in message:
                if not isinstance(message["enabled"], bool):
                    raise ValueError("Voiceの有効・無効は真偽値で指定してください。")
                existing["enabled"] = message["enabled"]
            _save_voice_config(value)
            return {"ok": True}
        if action == "delete":
            delete_file = bool(message.get("deleteManagedFile"))
            if delete_file and existing.get("managed_by") != "irodori-voice-reader":
                raise ValueError("既存の元ファイルは削除できません。登録だけを削除してください。")
            value["voices"].remove(existing)
            _save_voice_config(value)
            if delete_file:
                for filename in ("reference.wav", "speaker.safetensors", "model.safetensors"):
                    (folder / filename).unlink(missing_ok=True)
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            return {"ok": True, "deletedManagedFile": delete_file}
        raise ValueError("未対応のVoice操作です。")


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")


def _log_planner_trace(path, profile_name, speaker_tag_policy, trace):
    """Emit a UTF-8 diagnostic record without changing planner output."""
    record = {
        "event": "planner_trace",
        "path": path,
        "profile": profile_name,
        "speaker_tag_policy": speaker_tag_policy,
        "input": trace.get("input", ""),
        "planner_internal": {
            **(trace.get("internal") or {}),
            "normalized_text": trace.get("normalized_text", ""),
            "filtered_text": trace.get("filtered_text", ""),
            "speaker_segments": trace.get("speaker_segments", []),
        },
        "output": {
            "chunk_text": [str(item.get("text", "")) for item in trace.get("chunks", [])],
            "chunks": trace.get("chunks", []),
        },
    }
    print("[planner] " + json.dumps(record, ensure_ascii=False, separators=(",", ":")), flush=True)


def _safe_timing_context(payload):
    """Keep only identifiers needed to correlate API timing with Firefox."""
    raw = payload.get("timing_context")
    if not isinstance(raw, dict):
        return {}
    context = {}
    for key in ("message_id", "chunk_index", "chunk_count"):
        value = raw.get(key)
        if key == "message_id":
            text = str(value or "")
            if text:
                context[key] = text[:160]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            context[key] = int(value)
    return context


def _timing_timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _timing_event(enabled, event, context, **fields):
    if not enabled:
        return
    record = {"event": event, "timestamp": _timing_timestamp(), **context, **fields}
    print("[timing] " + json.dumps(record, ensure_ascii=True, separators=(",", ":")), flush=True)


def _timing_header(value):
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(encoded).decode("ascii")


class Handler(BaseHTTPRequestHandler):
    server_version = "KurisuVoice/1.0"

    def log_message(self, fmt, *args):
        print(f"[api] {self.address_string()} {fmt % args}", flush=True)

    def end_headers(self):
        origin = self.headers.get("Origin", "")
        if trusted_extension_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header(
                "Access-Control-Expose-Headers",
                "X-Irodori-Timing-Lock-Wait-Ms, X-Irodori-Timing-Lock-Hold-Ms, X-Irodori-Timing-Diagnostics, X-Irodori-Engine, X-Irodori-Model, X-Irodori-Sref",
            )
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        super().end_headers()

    def _authorize_local_request(self, require_extension_origin=False):
        expected_port = int(STATE.api["port"])
        host = str(self.headers.get("Host", "")).strip().lower()
        allowed_hosts = {f"127.0.0.1:{expected_port}", f"localhost:{expected_port}"}
        if host not in allowed_hosts:
            self._send_json(403, {"error": "host_forbidden"})
            return False
        origin = self.headers.get("Origin", "")
        if origin and not trusted_extension_origin(origin):
            self._send_json(403, {"error": "origin_forbidden"})
            return False
        if require_extension_origin and not trusted_extension_origin(origin):
            self._send_json(403, {"error": "extension_origin_required"})
            return False
        return True

    def do_OPTIONS(self):
        if not self._authorize_local_request(require_extension_origin=True):
            return
        requested_method = str(self.headers.get("Access-Control-Request-Method", "")).upper()
        if requested_method not in {"GET", "POST"}:
            self._send_json(403, {"error": "preflight_method_forbidden"})
            return
        requested_headers = {
            item.strip().lower()
            for item in str(self.headers.get("Access-Control-Request-Headers", "")).split(",")
            if item.strip()
        }
        if not requested_headers.issubset({"content-type"}):
            self._send_json(403, {"error": "preflight_header_forbidden"})
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status, value):
        body = _json_bytes(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _request_json(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        limit = 96 * 1024 * 1024 if urlparse(self.path).path.rstrip("/") == "/voices/import" else 2_000_000
        if length <= 0 or length > limit:
            raise ValueError("JSON本文が空、または大きすぎます。")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSONオブジェクトを送信してください。")
        return value

    def _input(self, payload):
        text = str(payload.get("input", payload.get("text", "")))
        if not text.strip():
            raise ValueError("inputが空です。")
        if len(text) > int(STATE.api["max_input_chars"]):
            raise ValueError(f"inputは{STATE.api['max_input_chars']}文字以内にしてください。")
        return text

    @staticmethod
    def _engine_name(payload=None, query=None):
        payload = payload if isinstance(payload, dict) else {}
        query = query if isinstance(query, dict) else {}
        value = payload.get("engine") or payload.get("mode") or payload.get("engine_mode")
        if value is None:
            value = (query.get("engine") or ["standard"])[0]
        return normalize_engine(value)

    def do_GET(self):
        if not self._authorize_local_request():
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path == "/capabilities":
                self._send_json(200, api_capabilities())
            elif path == "/voices/state":
                self._send_json(200, voice_state())
            elif path in {"/health", "/v1/health"}:
                explicit_engine = bool((query.get("engine") or [""])[0].strip())
                requested_engine = self._engine_name(query=query)
                if explicit_engine:
                    _, engine = STATE.engine(engine_name=requested_engine)
                    backend_ready = bool(engine.backend.health())
                else:
                    candidates = ("standard", "v5_pdd4_gpu", "v5_pdd4_cpu", "v5_pdd2_gpu", "v5_pdd2_cpu", "v5_sref")

                    def _probe(name):
                        try:
                            _, cand_engine = STATE.engine(engine_name=name)
                            return name, bool(cand_engine.backend.health())
                        except Exception:
                            return name, False

                    backend_ready = False
                    executor = ThreadPoolExecutor(max_workers=len(candidates))
                    try:
                        futures = [executor.submit(_probe, name) for name in candidates]
                        for fut in as_completed(futures):
                            cand_name, ok = fut.result()
                            if ok:
                                requested_engine = cand_name
                                backend_ready = True
                                break
                    finally:
                        executor.shutdown(wait=False, cancel_futures=True)
                self._send_json(200 if backend_ready else 503, {
                    "status": "ok" if backend_ready else "unavailable",
                    "backend": "speech.cpp" if requested_engine in V5_SPEECH_CPP_ENGINES else "audio.cpp",
                    "device": STATE.device_for_engine(requested_engine),
                    "host": "127.0.0.1",
                    "port": STATE.api["port"],
                    "engine": requested_engine,
                    "model": STATE.model(requested_engine),
                    "engines": {
                        name: {"label": ENGINE_LABELS[name], "model": STATE.model(name), "endpoint": f"http://127.0.0.1:{STATE.api['port']}"}
                        for name in ENGINE_LABELS
                    },
                    "model_lifecycle": "resident",
                    "backend_ready": backend_ready,
                })
            elif path in {"/voices", "/v1/voices"}:
                requested_engine = self._engine_name(query=query)
                registry = STATE.standard_voices if requested_engine == "standard" else STATE.voices
                self._send_json(200, {"voices": registry.list(engine_name=requested_engine)})
            elif path in {"/settings/long-text", "/v1/settings/long-text"}:
                requested_engine = self._engine_name(query=query)
                _, profile = STATE.profile(engine_name=requested_engine)
                default_chars = 80 if requested_engine in V5_PDD_CPU_ENGINES else (240 if requested_engine in V5_SPEECH_CPP_ENGINES else 120)
                self._send_json(200, {
                    "enabled": True,
                    "target_seconds": 25,
                    "estimated_chars_per_second": 4.8,
                    "max_chars": int(profile.get("storyteller_target_chars") or profile.get("target_chars") or default_chars),
                    "priorities": ["。！？", "、", "改行", "最大文字数"],
                    "preserve_dialogue": True,
                    "keep_character_tags_separate": True,
                    "processor": "kurisu_voice/planner.py",
                })
            elif path == "/v1/speakers":
                _, profile = STATE.profile()
                folder = Path(profile["speaker_voice_dir"])
                speakers = [{"id": item.stem, "file": item.name} for item in sorted(folder.rglob("*.wav"))] if folder.is_dir() else []
                self._send_json(200, {"speakers": speakers})
            elif path == "/v1/profiles":
                self._send_json(200, {"profiles": list(STATE.profiles), "selected": STATE.config.get("chunk_profile_name")})
            else:
                self._send_json(404, {"error": "not_found"})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})

    def do_POST(self):
        # Require a browser-extension Origin for every POST, not just Voice
        # administration. This covers synthesis, reload and shutdown alike.
        # Host validation also prevents DNS-rebinding requests from web pages.
        if not self._authorize_local_request(require_extension_origin=True):
            return
        path = urlparse(self.path).path.rstrip("/")
        try:
            payload = self._request_json()
            if path == "/shutdown" or path in {"/voices/import", "/voices/update", "/voices/delete"}:
                if path == "/shutdown":
                    stop_api(self)
                else:
                    if API_STOPPING.is_set():
                        self._send_json(503, {"error": "API is stopping"})
                        return
                    self._send_json(200, voice_change(path.rsplit("/", 1)[-1], payload))
                return
            if API_STOPPING.is_set():
                self._send_json(503, {"error": "API is stopping"})
                return
            if path == "/v1/reload":
                STATE.reload()
                self._send_json(200, {"status": "reloaded"})
                return
            if path == "/v1/preview/sref":
                text = self._input(payload)
                preview_limit = min(500, int(STATE.api["max_input_chars"]))
                if len(text) > preview_limit:
                    raise ValueError(f"試聴テキストは{preview_limit}文字以内にしてください。")
                sref_normalized = normalize_sref_expression(payload.get("sref"))
                raw_engine = payload.get("engine") or payload.get("mode") or payload.get("engine_mode")
                requested_engine = normalize_engine(raw_engine) if raw_engine is not None else "v5_sref"
                if requested_engine not in V5_SREF_ENGINES:
                    self._send_json(400, {
                        "error": "v5_sref_required",
                        "message": "sref 試聴は v5-sref エンジン専用です。生成エンジンを Irodori v5-sref に切り替えてください。",
                    })
                    return
                selected, engine = STATE.engine(payload.get("profile"), None, "preserve", requested_engine)
                if not engine.backend.health():
                    self._send_json(503, {
                        "error": "backend_unavailable",
                        "message": "v5-sref バックエンドが起動していません。生成エンジンを Irodori v5-sref に切り替えてから試聴してください。",
                    })
                    return
                if not SYNTHESIS_LOCK.acquire(timeout=600):
                    self._send_json(503, {"error": "busy", "message": "音声生成キューがタイムアウトしました。"})
                    return
                try:
                    options = {
                        "sref": sref_normalized,
                        "voice_stable": (requested_engine == "v5_sref_stable"),
                        "split_options": {"enabled": True, "max_chars": 240, "strategy": "v5_sref"},
                    }
                    if "seed" in payload:
                        options["seed"] = int(payload["seed"])
                    if "num_inference_steps" in payload or "num_steps" in payload:
                        options["num_steps"] = int(payload.get("num_inference_steps", payload.get("num_steps")))
                    trace = {}
                    try:
                        result = engine.synthesize(text, options, trace=trace)
                    except requests.RequestException as exc:
                        self._send_json(503, {
                            "error": "backend_unavailable",
                            "message": f"v5-sref バックエンドへ接続できません: {exc}",
                        })
                        return
                    finally:
                        _log_planner_trace(path, selected, "preserve", trace)
                    body = result.wav_path.read_bytes()
                    result.wav_path.unlink(missing_ok=True)
                finally:
                    SYNTHESIS_LOCK.release()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", 'inline; filename="sref_preview.wav"')
                self.send_header("X-Irodori-Engine", requested_engine)
                self.send_header("X-Irodori-Model", STATE.model(requested_engine))
                self.send_header("X-Irodori-Sref", sref_normalized)
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/v1/preview/caption":
                text = self._input(payload)
                preview_limit = min(500, int(STATE.api["max_input_chars"]))
                if len(text) > preview_limit:
                    raise ValueError(f"試聴テキストは{preview_limit}文字以内にしてください。")
                caption_normalized = normalize_voice_caption(payload.get("voice_caption") if "voice_caption" in payload else payload.get("voiceCaption"))
                raw_engine = payload.get("engine") or payload.get("mode") or payload.get("engine_mode")
                requested_engine = normalize_engine(raw_engine) if raw_engine is not None else "v5_pdd4_gpu"
                if requested_engine not in V5_PDD_ENGINES:
                    self._send_json(400, {
                        "error": "v5_pdd_required",
                        "message": "Voice Caption 試聴は v5-pdd4 / v5-pdd2 エンジン専用です。生成エンジンを PDD 系へ切り替えてください。",
                    })
                    return
                selected, engine = STATE.engine(payload.get("profile"), None, "preserve", requested_engine)
                if not engine.backend.health():
                    self._send_json(503, {
                        "error": "backend_unavailable",
                        "message": "v5-pdd バックエンドが起動していません。生成エンジンを v5-pdd4 または v5-pdd2 に切り替えてから試聴してください。",
                    })
                    return
                if not SYNTHESIS_LOCK.acquire(timeout=600):
                    self._send_json(503, {"error": "busy", "message": "音声生成キューがタイムアウトしました。"})
                    return
                try:
                    default_pdd_chars = 80 if requested_engine in V5_PDD_CPU_ENGINES else 240
                    split_strategy = "v5_pdd_cpu" if requested_engine in V5_PDD_CPU_ENGINES else "v5_pdd"
                    options = {
                        "voice_caption": caption_normalized,
                        "split_options": {"enabled": True, "max_chars": default_pdd_chars, "strategy": split_strategy},
                    }
                    req_decoder = _parse_optional_pdd_codec_decoder(payload)
                    if req_decoder:
                        options["codec_decoder"] = req_decoder
                    if "seed" in payload:
                        options["seed"] = int(payload["seed"])
                    trace = {}
                    try:
                        result = engine.synthesize(text, options, trace=trace)
                    except requests.RequestException as exc:
                        self._send_json(503, {
                            "error": "backend_unavailable",
                            "message": f"v5-pdd バックエンドへ接続できません: {exc}",
                        })
                        return
                    finally:
                        _log_planner_trace(path, selected, "preserve", trace)
                    body = result.wav_path.read_bytes()
                    result.wav_path.unlink(missing_ok=True)
                finally:
                    SYNTHESIS_LOCK.release()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", 'inline; filename="caption_preview.wav"')
                self.send_header("X-Irodori-Engine", requested_engine)
                self.send_header("X-Irodori-Model", STATE.model(requested_engine))
                self.end_headers()
                self.wfile.write(body)
                return
            text = self._input(payload)
            speaker_tag_policy = str(payload.get("speaker_tag_policy") or "profile").lower()
            if speaker_tag_policy not in {"profile", "preserve"}:
                raise ValueError("speaker_tag_policyはprofileまたはpreserveを指定してください。")
            requested_engine = self._engine_name(payload=payload)
            selected, engine = STATE.engine(payload.get("profile"), payload.get("voice"), speaker_tag_policy, requested_engine)
            if path == "/v1/plan":
                trace = {}
                chunks = engine.plan(text, payload.get("split_options"), trace=trace)
                _log_planner_trace(path, selected, speaker_tag_policy, trace)
                self._send_json(200, {"profile": selected, "engine": requested_engine, "model": STATE.model(requested_engine), "speaker_tag_policy": speaker_tag_policy, "chunks": chunks})
            elif path in {"/tts", "/v1/tts", "/v1/synthesize", "/v1/audio/speech"}:
                timing_enabled = bool(payload.get("timing_debug"))
                timing_context = _safe_timing_context(payload)
                wait_started = time.perf_counter() if timing_enabled else None
                wait_started_at = _timing_timestamp() if timing_enabled else None
                _timing_event(timing_enabled, "synthesis_lock_wait_start", timing_context)
                acquired = SYNTHESIS_LOCK.acquire(timeout=600)
                if not acquired:
                    wait_ms = round((time.perf_counter() - wait_started) * 1000.0, 1) if wait_started is not None else None
                    _timing_event(timing_enabled, "synthesis_lock_timeout", timing_context, elapsed_ms=wait_ms)
                    self._send_json(503, {"error": "busy", "message": "音声生成キューがタイムアウトしました。"})
                    return
                acquired_at = time.perf_counter() if timing_enabled else None
                acquired_at_timestamp = _timing_timestamp() if timing_enabled else None
                wait_ms = round((acquired_at - wait_started) * 1000.0, 1) if acquired_at is not None else None
                _timing_event(timing_enabled, "synthesis_lock_acquired", timing_context, elapsed_ms=wait_ms)
                trace_path = None
                trace_start = 0
                if timing_enabled and requested_engine == "voice_stable":
                    trace_path = stable_trace_path(ROOT)
                    trace_start = trace_offset(trace_path)
                body = None
                stable_diagnostics = {"attempts": [], "session_wall_ms": None, "trace_end": None, "stable_markers": False}
                try:
                    options = {}
                    if "seed" in payload:
                        options["seed"] = int(payload["seed"])
                    if requested_engine not in V5_PDD_ENGINES and ("num_inference_steps" in payload or "num_steps" in payload):
                        options["num_steps"] = int(payload.get("num_inference_steps", payload.get("num_steps")))
                    if isinstance(payload.get("split_options"), dict):
                        options["split_options"] = payload["split_options"]
                    # Preserve profile/voice-id callers while allowing an
                    # explicit WAV or speaker embedding for this request.
                    reference = payload.get("reference")
                    if not isinstance(reference, dict):
                        reference = {}
                    voice_ref = payload.get("voice_ref")
                    speaker_embedding = payload.get("speaker_embedding_path")
                    if not voice_ref and reference.get("path_mode") == "wav":
                        voice_ref = reference.get("path")
                    if not speaker_embedding and reference.get("path_mode") == "speaker_embedding":
                        speaker_embedding = reference.get("path")
                    if voice_ref and speaker_embedding:
                        raise ValueError("reference WAV and speaker embedding cannot be used together")
                    sref_val = payload.get("sref") or (reference.get("sref") if reference.get("path_mode") == "sref" else "")
                    caption_val = (
                        payload.get("voice_caption")
                        or payload.get("voiceCaption")
                        or (reference.get("voice_caption") if reference.get("path_mode") == "voice_caption" else "")
                    )
                    if sref_val and caption_val:
                        raise ValueError("sref と Voice Caption は同時に指定できません。")
                    if sref_val:
                        if requested_engine not in V5_SREF_ENGINES:
                            raise ValueError("sref 指定は v5-sref エンジン専用です。")
                        options["sref"] = normalize_sref_expression(sref_val)
                    if caption_val:
                        if requested_engine not in V5_PDD_ENGINES:
                            raise ValueError("Voice Caption 指定は v5-pdd4 / v5-pdd2 エンジン専用です。")
                        options["voice_caption"] = normalize_voice_caption(caption_val)
                    if voice_ref:
                        options["voice_ref_path"] = str(voice_ref)
                    if speaker_embedding:
                        options["speaker_embedding_path"] = str(speaker_embedding)
                    if requested_engine in V5_SREF_ENGINES:
                        options["voice_stable"] = (requested_engine == "v5_sref_stable")
                    if requested_engine in V5_PDD_ENGINES:
                        req_decoder = _parse_optional_pdd_codec_decoder(payload)
                        if req_decoder:
                            options["codec_decoder"] = req_decoder
                    trace = {}
                    try:
                        result = engine.synthesize(text, options, trace=trace)
                    finally:
                        _log_planner_trace(path, selected, speaker_tag_policy, trace)
                    body = result.wav_path.read_bytes()
                    result.wav_path.unlink(missing_ok=True)
                finally:
                    hold_ms = round((time.perf_counter() - acquired_at) * 1000.0, 1) if acquired_at is not None else None
                    released_at_timestamp = _timing_timestamp() if timing_enabled else None
                    SYNTHESIS_LOCK.release()
                    _timing_event(timing_enabled, "synthesis_lock_released", timing_context, elapsed_ms=hold_ms)
                if timing_enabled and trace_path is not None:
                    stable_diagnostics = collect_trace(trace_path, trace_start)
                timing_diagnostics = {
                    "timing_context": timing_context,
                    "lock": {
                        "wait_ms": wait_ms,
                        "hold_ms": hold_ms,
                        "wait_start": wait_started_at,
                        "acquired": acquired_at_timestamp,
                        "released": released_at_timestamp,
                    },
                    "stable": stable_diagnostics,
                }
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Disposition", 'inline; filename="kurisu_voice.wav"')
                self.send_header("X-Kurisu-Profile", selected.encode("ascii", "ignore").decode("ascii") or "profile")
                self.send_header("X-Irodori-Engine", requested_engine)
                self.send_header("X-Irodori-Model", STATE.model(requested_engine))
                if timing_enabled:
                    self.send_header("X-Irodori-Timing-Lock-Wait-Ms", str(wait_ms if wait_ms is not None else ""))
                    self.send_header("X-Irodori-Timing-Lock-Hold-Ms", str(hold_ms if hold_ms is not None else ""))
                    self.send_header("X-Irodori-Timing-Diagnostics", _timing_header(timing_diagnostics))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send_json(404, {"error": "not_found"})
        except KeyError as exc:
            self._send_json(404, {"error": str(exc).strip("'")})
        except (ValueError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except Exception as exc:
            self._send_json(500, {"error": str(exc)})


def main():
    PID_PATH.parent.mkdir(parents=True, exist_ok=True)
    PID_PATH.write_text(str(os.getpid()), encoding="ascii")
    server = ThreadingHTTPServer(("127.0.0.1", STATE.api["port"]), Handler)
    print(f"[Kurisu Voice API] http://127.0.0.1:{STATE.api['port']}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        PID_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
