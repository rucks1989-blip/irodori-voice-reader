import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "irodori-api" / "resolve_speech_gpu.ps1"


def run_resolver(devices_output, configured="auto", fallback="gpu"):
    lines_json = json.dumps(devices_output, ensure_ascii=False)
    script = f"""
$ErrorActionPreference = 'Stop'
. '{str(HELPER).replace("'", "''")}'
$lines = ConvertFrom-Json -InputObject '{lines_json.replace("'", "''")}'
$res = Resolve-SpeechGpuDevice -ConfiguredDevice '{configured.replace("'", "''")}' -FallbackDevice '{fallback.replace("'", "''")}' -DevicesOutput @($lines)
$shim = Test-ShouldUseHighPerfGpuShim -ConfiguredDevice '{configured.replace("'", "''")}'
[pscustomobject]@{{
    device = $res.Device
    kind = $res.Kind
    adapterName = $res.AdapterName
    explicit = [bool]$res.Explicit
    useHighPerfShim = [bool]$shim
}} | ConvertTo-Json -Compress
"""
    proc = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=True,
    )
    return json.loads(proc.stdout.strip())


class SpeechGpuSelectionTests(unittest.TestCase):
    def test_dual_gpu_igpu_first_prefers_dgpu(self):
        lines = [
            "Vulkan0    igpu  Intel(R) UHD Graphics, 8.7 GB, 7.8 GB free",
            "Vulkan1    gpu   NVIDIA GeForce RTX 2060, 6.5 GB, 5.7 GB free",
            "CPU        cpu   Intel(R) Core(TM) i7-10875H CPU @ 2.30GHz, 17.0 GB, 6.6 GB free",
        ]
        for configured in ("auto", "gpu"):
            res = run_resolver(lines, configured=configured, fallback="gpu")
            self.assertEqual(res["device"], "Vulkan1")
            self.assertEqual(res["kind"], "gpu")
            self.assertEqual(res["adapterName"], "NVIDIA GeForce RTX 2060")
            self.assertFalse(res["explicit"])
            self.assertTrue(res["useHighPerfShim"])

    def test_dual_gpu_dgpu_first_selects_dgpu(self):
        lines = [
            "Vulkan0    gpu   NVIDIA GeForce RTX 2060, 6.5 GB, 5.7 GB free",
            "Vulkan1    igpu  Intel(R) UHD Graphics, 8.7 GB, 7.8 GB free",
            "CPU        cpu   Intel(R) Core(TM) i7-10875H CPU @ 2.30GHz, 17.0 GB, 6.6 GB free",
        ]
        res = run_resolver(lines, configured="auto", fallback="auto")
        self.assertEqual(res["device"], "Vulkan0")
        self.assertEqual(res["kind"], "gpu")
        self.assertEqual(res["adapterName"], "NVIDIA GeForce RTX 2060")
        self.assertFalse(res["explicit"])
        self.assertTrue(res["useHighPerfShim"])

    def test_dual_amd_prefers_discrete_radeon(self):
        lines = [
            "Vulkan0    igpu  AMD Radeon(TM) Graphics, 4.0 GB, 3.8 GB free",
            "Vulkan1    gpu   AMD Radeon RX 7800 XT, 16.0 GB, 15.5 GB free",
            "CPU        cpu   AMD Ryzen 7 7840HS, 32.0 GB, 24.0 GB free",
        ]
        res = run_resolver(lines, configured="auto", fallback="gpu")
        self.assertEqual(res["device"], "Vulkan1")
        self.assertEqual(res["kind"], "gpu")
        self.assertEqual(res["adapterName"], "AMD Radeon RX 7800 XT")

    def test_single_igpu_only_falls_back_to_igpu(self):
        lines = [
            "Vulkan0    igpu  Intel(R) UHD Graphics, 8.0 GB, 7.0 GB free",
            "CPU        cpu   Intel(R) Core(TM) i5-1240P, 16.0 GB, 10.0 GB free",
        ]
        res = run_resolver(lines, configured="auto", fallback="gpu")
        self.assertEqual(res["device"], "Vulkan0")
        self.assertEqual(res["kind"], "igpu")
        self.assertEqual(res["adapterName"], "Intel(R) UHD Graphics")

    def test_cpu_only_uses_fallback_device(self):
        lines = [
            "CPU        cpu   Intel(R) Core(TM) i5-10210U, 8.0 GB, 4.0 GB free",
        ]
        self.assertEqual(run_resolver(lines, configured="auto", fallback="auto")["device"], "auto")
        self.assertEqual(run_resolver(lines, configured="gpu", fallback="gpu")["device"], "gpu")

    def test_explicit_override_is_honored_without_shim(self):
        lines = [
            "Vulkan0    gpu   NVIDIA GeForce RTX 2060, 6.5 GB, 5.7 GB free",
            "Vulkan1    igpu  Intel(R) UHD Graphics, 8.7 GB, 7.8 GB free",
        ]
        res_vk = run_resolver(lines, configured="Vulkan1", fallback="gpu")
        self.assertEqual(res_vk["device"], "Vulkan1")
        self.assertTrue(res_vk["explicit"])
        self.assertFalse(res_vk["useHighPerfShim"])

        res_cpu = run_resolver(lines, configured="cpu", fallback="gpu")
        self.assertEqual(res_cpu["device"], "cpu")
        self.assertEqual(res_cpu["kind"], "cpu")
        self.assertEqual(res_cpu["adapterName"], "CPU")
        self.assertTrue(res_cpu["explicit"])
        self.assertFalse(res_cpu["useHighPerfShim"])

    def test_software_renderer_is_skipped(self):
        lines = [
            "Vulkan0    gpu   Microsoft Basic Render Driver, 8.0 GB, 8.0 GB free",
            "Vulkan1    igpu  Intel(R) UHD Graphics, 8.0 GB, 7.0 GB free",
            "CPU        cpu   Intel(R) Core(TM) i7-10750H, 16.0 GB, 10.0 GB free",
        ]
        res = run_resolver(lines, configured="auto", fallback="gpu")
        self.assertEqual(res["device"], "Vulkan1")
        self.assertEqual(res["kind"], "igpu")
        self.assertEqual(res["adapterName"], "Intel(R) UHD Graphics")


if __name__ == "__main__":
    unittest.main()
