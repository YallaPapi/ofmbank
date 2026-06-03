"""Transcription layer — faster-whisper, GPU-first with automatic CPU fallback.

transcribe(audio_path) -> {"text": full, "segments": [{start,end,text}, ...],
                          "language": code, "duration": seconds, "device": used}

Config (all optional, via .env):
  WHISPER_MODEL    model size: tiny|base|small|medium|large-v3   (default small)
  WHISPER_DEVICE   auto|cuda|cpu                                 (default auto)
  WHISPER_COMPUTE  override compute_type (else chosen per device)

GPU notes (Windows): faster-whisper's CUDA backend needs cuBLAS + cuDNN DLLs. We
ship them via the pip packages nvidia-cublas-cu12 / nvidia-cudnn-cu12; their bin
dirs aren't on PATH automatically on Windows, so we register them with
os.add_dll_directory before loading a CUDA model. On 'auto', a CUDA load failure
(e.g. an unsupported GPU arch) transparently falls back to CPU.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

MODEL_SIZE = os.environ.get("WHISPER_MODEL", "small").strip()
DEVICE_PREF = os.environ.get("WHISPER_DEVICE", "auto").strip().lower()
COMPUTE_OVERRIDE = os.environ.get("WHISPER_COMPUTE", "").strip()

_model = None      # cached WhisperModel
_model_device = None


def _register_cuda_dlls():
    """Make the pip-installed NVIDIA cuBLAS/cuDNN/nvrtc DLLs loadable on Windows.

    No-op off Windows or if the packages aren't present. ctranslate2's CUDA deps
    are delay-loaded, so Windows resolves them via the PATH search order — not via
    os.add_dll_directory (which only affects LOAD_LIBRARY_SEARCH_USER_DIRS calls).
    We therefore prepend the bin dirs to PATH, and add_dll_directory as a belt-
    and-suspenders. Without this, CUDA transcription dies at the first matmul with
    'Library cublas64_12.dll is not found or cannot be loaded'.
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import nvidia  # the namespace package from nvidia-*-cu12 wheels
    except Exception:
        return
    bindirs = []
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        for root in nvidia.__path__:
            bindir = Path(root) / sub / "bin"
            if bindir.is_dir():
                bindirs.append(str(bindir))
    for d in bindirs:
        try:
            os.add_dll_directory(d)
        except Exception:
            pass
    if bindirs:
        os.environ["PATH"] = os.pathsep.join(bindirs) + os.pathsep + os.environ.get("PATH", "")


def _load(device, compute_type):
    from faster_whisper import WhisperModel
    return WhisperModel(MODEL_SIZE, device=device, compute_type=compute_type)


def get_model():
    """Load (once) and cache the WhisperModel, honoring device preference.

    auto: try CUDA, fall back to CPU on any load error.
    cuda/cpu: use exactly that (cuda still registers the DLLs first).
    """
    global _model, _model_device
    if _model is not None:
        return _model, _model_device

    want_cuda = DEVICE_PREF in ("auto", "cuda")
    if want_cuda:
        _register_cuda_dlls()
        compute = COMPUTE_OVERRIDE or "float16"
        try:
            _model = _load("cuda", compute)
            _model_device = "cuda"
            print(f"[transcribe] model '{MODEL_SIZE}' on cuda ({compute}).")
            return _model, _model_device
        except Exception as e:
            if DEVICE_PREF == "cuda":
                raise
            print(f"[transcribe] CUDA unavailable ({type(e).__name__}: {e}); "
                  f"falling back to CPU.")

    compute = COMPUTE_OVERRIDE or "int8"
    _model = _load("cpu", compute)
    _model_device = "cpu"
    print(f"[transcribe] model '{MODEL_SIZE}' on cpu ({compute}).")
    return _model, _model_device


def transcribe(audio_path, beam_size=5):
    """Transcribe one audio file. Returns dict with text + timestamped segments."""
    model, device = get_model()
    segments, info = model.transcribe(str(audio_path), beam_size=beam_size)

    segs, parts = [], []
    for s in segments:               # generator — iterating runs the transcription
        txt = s.text.strip()
        segs.append({"start": float(s.start), "end": float(s.end), "text": txt})
        parts.append(txt)

    return {
        "text": " ".join(parts).strip(),
        "segments": segs,
        "language": getattr(info, "language", None),
        "duration": float(getattr(info, "duration", 0.0)),
        "device": device,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python transcribe.py <audio_file>")
        sys.exit(1)
    out = transcribe(sys.argv[1])
    print(f"\ndevice={out['device']} lang={out['language']} "
          f"dur={out['duration']:.0f}s segments={len(out['segments'])}")
    print("--- first 400 chars ---")
    print(out["text"][:400])
