# -*- mode: python ; coding: utf-8 -*-
"""Freezes VG Vox into a single VGVox.exe.

    server\\venv\\Scripts\\python.exe -m PyInstaller packaging\\vg-vox.spec --noconfirm

The point is deployment, not speed: the target machine needs no Python, no
venv, no pip and no CUDA install. Nothing about the pipeline changes -- this is
the same faster-whisper and the same corrector.py, so `hotwords` priming and
every guard survive intact.

**One folder, not one file, and the GPU comes with it.**

`--onedir`. A onefile build of this unpacks its whole payload into a temporary
directory on every launch, and this payload is measured in gigabytes: the app
would take a minute to start each time and write 2.5 GB to the disk to do it.
The folder starts instantly and is what gets copied to another machine.

The CUDA runtime is included, all 16 DLLs and just under 2 GB of it. It is the
bulk of the build and it is not optional: Whisper large-v3 on this card takes
about ten seconds for a minute of dictation and several minutes on the CPU,
and a radiologist waiting minutes for a report has been given a slower way of
typing. The DLLs are flattened into the folder beside the exe rather than left
under nvidia/*/bin, because `nvidia` is a namespace package with no code -- it
does not survive freezing, so `cuda_paths` cannot find its __path__ and looks
in sys._MEIPASS instead.

To build a small CPU-only bundle instead, put 'nvidia' back in `excludes` and
drop `_cuda_dlls()`: cuda_paths catches the ImportError and returns [], so it
degrades rather than failing to start.

**The model is not bundled.** faster-whisper fetches it from Hugging Face on
first run and caches it under HF_HOME, exactly as the unfrozen app does. That
keeps the exe small but means the first launch on a new machine needs internet.

**WebView2 is not bundled either**, and does not need to be: the runtime is
part of Windows 11 and is installed with Edge on Windows 10. Where it is
genuinely absent, `appwindow.available()` returns False and the dashboard
opens in the default browser instead of a window.
"""

import os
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

# The reporting layer is data as much as code. registry.py finds all three
# through `Path(__file__).parent`, which PyInstaller resolves to
# sys._MEIPASS/radiology -- so the destinations have to match that name
# exactly or the app starts with no templates and reports nothing.
#
#   templates/  the 76 formats mined from the department's own PACS reports
#   formats/    the seven authored ones: CR CT DX MG MR US XA
#   data/       exemplars.json, the house-style examples the builder reads
datas += [
    (str(SERVER / "radiology" / "templates"), "radiology/templates"),
    (str(SERVER / "radiology" / "formats"), "radiology/formats"),
    (str(SERVER / "radiology" / "data"), "radiology/data"),
]

# The dashboard itself. webui.py serves it from `Path(__file__).parent/webui`,
# so it lands beside the frozen module.
datas += [(str(ROOT / "desktop" / "webui"), "desktop/webui")]

# pywebview ships the JavaScript it injects into the page -- the bridge the
# dashboard's fetch calls come back through. Without it the window opens and
# then does nothing at all, which is the worst way for this to fail.
datas += collect_data_files("webview")

# silero_vad_v6.onnx lives here. Without it `vad_filter` raises, and vad_filter
# is what stops Whisper narrating an empty room.
datas += collect_data_files("faster_whisper")
datas += collect_data_files("onnxruntime")

# Python.Runtime.dll and the WebView2 loader, both reached through pythonnet
# rather than imported, so nothing in the analysis points at them.
def _cuda_dlls():
    """cuBLAS and cuDNN, flattened next to the exe. See the module docstring."""
    from pathlib import Path as _Path

    found = []
    for root in (SERVER / "venv" / "Lib" / "site-packages" / "nvidia",):
        if _Path(root).is_dir():
            found += [(str(dll), ".") for dll in sorted(_Path(root).glob("*/bin/*.dll"))]
    return found


binaries = _cuda_dlls()
binaries += collect_dynamic_libs("pythonnet")
binaries += collect_dynamic_libs("clr_loader")
binaries += collect_dynamic_libs("ctranslate2")
binaries += collect_dynamic_libs("onnxruntime")
binaries += collect_dynamic_libs("av")
binaries += collect_dynamic_libs("tokenizers")
# Loaded through ctypes, so the analysis never sees it. Without it the report
# model cannot start and every dictation falls back to plain text.
binaries += collect_dynamic_libs("llama_cpp")
datas += collect_data_files("llama_cpp")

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
    # Reads the patient and the study out of the scan header.
    "pydicom",
    # The window. winforms is named explicitly because pywebview picks its
    # backend by importing candidates at runtime, which the analysis cannot
    # see; clr is how pythonnet reaches the WebView2 control.
    "webview",
    "webview.platforms.winforms",
    "clr",
]
hiddenimports += collect_submodules("faster_whisper")
hiddenimports += collect_submodules("ctranslate2")
# `radiology` is a package inside server/, reached by name from desktop/app.py
# the same way config and stt are.
hiddenimports += collect_submodules("radiology")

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

# PyInstaller sweeps up whatever runtime it finds. numpy.libs carries its own
# copy of the Microsoft C++ runtime -- msvcp140.dll 14.27, built in 2020 -- and
# it lands beside the exe, where it shadows the current one in System32.
#
# CTranslate2 and llama.cpp are built against a newer runtime, and the older
# one does not fail politely: the first build died with an access violation in
# msvcp140.dll partway through loading Whisper, and left no Python traceback at
# all, because a native crash does not raise. The log simply stopped.
#
#   Faulting module: MSVCP140.dll 14.27.29016.0   Exception code: 0xc0000005
#
# Dropped, so the loader finds the system's. That makes the VC++ redistributable
# a requirement on the target machine, which is not a new one -- CPython needs
# it too, so any machine that could run this from source already has it.
# Exact names only. numpy ships its own copy under a hashed name --
# msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll -- and links against it by
# that name, so it shadows nothing and removing it broke numpy outright:
#
#   DLL load failed while importing _multiarray_umath
#
# It is the plain names that are the problem, because those are the ones the
# loader finds first for every other library that asks for "MSVCP140.dll".
_SHADOWING_RUNTIME = {
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll",
    "msvcp140_codecvt_ids.dll", "vcruntime140.dll", "vcruntime140_1.dll",
    "concrt140.dll", "vccorlib140.dll",
}


def _is_vcruntime(name: str) -> bool:
    return Path(name).name.lower() in _SHADOWING_RUNTIME


_SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"

_swapped = []
_kept = []
for _entry in a.binaries:
    _dest, _src, _kind = _entry[0], _entry[1], _entry[2]
    if _is_vcruntime(_dest):
        _system = _SYSTEM32 / Path(_dest).name
        if _system.is_file():
            # Swapped, not dropped. Removing it outright was the second failed
            # build: numpy could not import _multiarray_umath, because
            # something still needed a plain-named runtime to be there. What
            # matters is only that it is the current one.
            _swapped.append(Path(_dest).name)
            _kept.append((Path(_dest).name, str(_system), _kind))
            continue
    _kept.append(_entry)

a.binaries = _kept
print(f"vg-vox.spec: C++ runtime taken from System32: {_swapped}")

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,   # onedir: the payload goes in COLLECT below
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

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="VG Vox",
)
