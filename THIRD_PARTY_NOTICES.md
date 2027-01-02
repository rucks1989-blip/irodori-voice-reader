# Third-party notices

Irodori Voice Reader includes browser extension, local API, and Native Messaging
Host source derived from the author's Irodori Browser Audio / irodori voice studio
projects. The MIT notice is retained in LICENSE. New installer code is MIT.

External components are not relicensed by this repository:

- audio.cpp: https://github.com/0xShug0/audio.cpp — Apache-2.0. Pinned upstream
  commit: `e12fc743ccb294753dcdced0be7778c76a178f95`. Changes are supplied as the
  `audio-cpp-stable-patch` and `audio-cpp-patch` directories. A backend release
  contains these notices and the upstream LICENSE. Build metadata identifies the
  upstream and patch hashes. The selected CPU baseline preset still requires
  SSE4.2/BMI2 as enabled by this pinned upstream; it is not universal x86 support.
  `apply_shared_session_patch.py` shares an identical normal/stable session so
  the two profile IDs do not allocate two sets of model weights.
- Irodori-TTS-500M-v3: https://huggingface.co/Aratako/Irodori-TTS-500M-v3 — MIT
  as declared by the model publisher. The model card includes restrictions on
  unauthorized impersonation, fraud and misinformation. Read the upstream card.
- irodori-cpu / irodori-cpu-windows: https://github.com/nyosegawa/irodori-cpu
  and https://github.com/ukr8b3g-cmyk/irodori-cpu-windows — Apache-2.0. Setup
  downloads the pinned `v0.1.0` release ZIP (`Irodori-CPU-Windows-x64.zip`) and
  verifies the complete SHA-256; binaries are not committed to this repository.
  Requires an x64 CPU with AVX2/FMA/F16C (falls back to `speech.cpp` CPU if unavailable).
- p1atdev/speech.cpp (`sref` branch): https://github.com/p1atdev/speech.cpp/tree/sref — MIT.
  Pinned upstream commit: `f14fa6e7f158ff09aaf6048ab2c73fe0c2221e82`. Because official
  Windows binaries are not published for the `sref` branch, this repository applies
  `patches/speech-cpp-voice-stable.patch` (enabling toggling `voice_stable` on/off)
  to the pinned MIT upstream source on GitHub Actions (`windows-2025`, Vulkan GPU + CPU)
  and publishes `speech-0.15.1-sref-windows-x64-vulkan.zip` in GitHub Release
  `v5-sref-runtime-0.15.1-voice-stable` with its MIT `LICENSE` and SHA-256 checksums.
- Irodori-TTS-v5-Small-Sref-GGUF: https://huggingface.co/p1atdev/Irodori-TTS-v5-Small-Sref-GGUF — MIT.
  Pinned revision: `2c3b8544eb95e54fb443d753035404f7a223cb6d` (`Irodori-TTS-1.3B-sref-v5-Q8_0.gguf`).
  Setup downloads directly from Hugging Face and verifies the complete SHA-256;
  model weights are not committed or attached to this repository's releases.
- GGUF conversion: https://huggingface.co/audio-cpp/audio.cpp-gguf . The setup
  downloads the pinned revision and verifies the complete SHA-256; model files
  are not committed or attached to this repository's releases.
- Python: PSF license. Python is obtained from its official package via winget.
- NumPy, Requests, SoundFile and their dependencies retain their licenses.
  Dependencies are installed into a local virtual environment from PyPI.
- Microsoft Visual Studio Build Tools, Windows SDK and C++ runtime: Microsoft
  terms. Optional build prerequisite installation uses Microsoft's winget
  package. No license keys or compiler installations are included here.
- NVIDIA CUDA Toolkit and runtime: NVIDIA CUDA EULA. GPU builds install or use
  an appropriate Toolkit with consent. The optional stable GPU package includes
  only the CUDA 12.6 runtime redistributables listed below, not the compiler,
  SDK, driver or developer tools. These components are not licensed under MIT.
- Git for Windows: its bundled license terms. Optional prerequisite for source
  building, acquired via winget after consent.

No reference voices, speaker embeddings, personal training weights, generated
audio, browser profiles, or external chat contents are distributed. Use only
reference audio you have permission to use.

## Stable GPU package redistribution

The retained [CUDA 12.6 EULA](docs/licenses/NVIDIA-CUDA-12.6-EULA.html),
Supplement 2.6 Attachment A, identifies CUDA Runtime (cudart), CUDA BLAS
(cublas/cublasLt), and CUDA FFT (cufft) Windows libraries, including versioned
filenames, as redistributable with an application under its distribution terms.
They are supplied only as runtime dependencies of Irodori Voice Reader.
No NVIDIA endorsement is implied. NVIDIA components retain their original
proprietary license restrictions; this project's source license does not
relicense them. Applicable third-party library notices are retained in that EULA.

The GPU package records exact sizes and SHA-256 hashes in the download catalog.
Its runtime DLLs are `cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`,
and `cufft64_11.dll`, from the selected CUDA 12.6 toolchain. The corresponding
license document is also included inside the GPU asset ZIP.

Microsoft requires comparing dependencies with the applicable REDIST list;
see [Determine which DLLs to redistribute](https://learn.microsoft.com/en-us/cpp/windows/determining-which-dlls-to-redistribute?view=msvc-170)
and [Visual Studio license terms](https://visualstudio.microsoft.com/license-terms/).
The GPU package does not copy arbitrary Microsoft DLLs from existing apps.
Setup uses the official VC++ Redistributable package where required.
