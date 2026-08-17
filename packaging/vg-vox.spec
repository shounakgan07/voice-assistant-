# -*- mode: python ; coding: utf-8 -*-
"""Freezes VG Vox into a single VGVox.exe.

    server\\venv\\Scripts\\python.exe -m PyInstaller packaging\\vg-vox.spec --noconfirm

The point is deployment, not speed: the target machine needs no Python, no
venv, no pip and no CUDA install. Nothing about the pipeline changes -- this is
the same faster-whisper and the same corrector.py, so `hotwords` priming and
every guard survive intact.

**CPU-only on purpose.** cuBLAS and cuDNN arrive via the nvidia-*-cu12 wheels
and run to roughly 1.5 GB, which would dwarf everything else in the bundle.
`nvidia` is excluded; cuda_paths.register_cuda_libraries catches the ImportError
and returns [], so a GPU machine degrades to CPU rather than failing to start.
Drop 'nvidia' from `excludes` to build a GPU bundle.

**The model is not bundled.** faster-whisper fetches it from Hugging Face on
first run and caches it under HF_HOME, exactly as the unfrozen app does. That
keeps the exe small but means the first launch on a new machine needs internet.
"""

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

ROOT = Path(SPECPATH).parent
SERVER = ROOT / "server"

# Read at runtime through config.VOCAB_DATA_DIR, which resolves to
# sys._MEIPASS/vocab/data once frozen.
datas = [(str(SERVER / "vocab" / "data"), "vocab/data")]

# silero_vad_v6.onnx lives here. Without it `vad_filter` raises, and vad_filter
# is what stops Whisper narrating an empty room.
datas += collect_data_files("faster_whisper")
datas += collect_data_files("onnxruntime")

binaries = collect_dynamic_libs("ctranslate2")
binaries += collect_dynamic_libs("onnxruntime")
binaries += collect_dynamic_libs("av")
binaries += collect_dynamic_libs("tokenizers")

# `config`, `corrector`, `stt` and `cuda_paths` are top-level modules inside
# server/, imported by name from desktop/pipeline.py. PyInstaller finds them
# through pathex, but only if it is told they are wanted.
hiddenimports = [
    "config",
    "corrector",
    "stt",
    "cuda_paths",
    "vocab",
    "vocab.loader",
    "vocab.phonetics",
    "sounddevice",
]
hiddenimports += collect_submodules("faster_whisper")
hiddenimports += collect_submodules("ctranslate2")

a = Analysis(
    [str(ROOT / "packaging" / "vg_vox.py")],
    pathex=[str(ROOT), str(SERVER)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "nvidia",  # see the module docstring
        # Pillow is build-time only -- packaging/make_icon.py uses it to turn
        # logo.png into vgvox.ico and the embedded tray bytes. Installing it in
        # the venv was enough for the analysis to sweep all 82 of its modules
        # into the bundle and add 6 MB to the exe for nothing at runtime.
        "PIL",
        # The web backend is installed in the venv but is no longer part of
        # this app. llama_cpp is NOT excluded -- desktop/refine.py loads a GGUF
        # through it -- which is what makes this bundle large.
        "fastapi",
        "uvicorn",
        "starlette",
        "ollama",
        # Test and notebook machinery that gets pulled in transitively.
        "matplotlib",
        "pytest",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="VGVox",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    # A tray app has no business owning a console window. Everything that would
    # have gone to stdout goes to %LOCALAPPDATA%\VGVox\desktop.log
    # instead -- including `--check`, which is why _say falls back to logging.
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "packaging" / "vgvox.ico"),
)
