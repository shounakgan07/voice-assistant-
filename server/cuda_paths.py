"""Make the pip-installed CUDA runtime libraries findable on Windows.

CTranslate2 links against cuBLAS and cuDNN at load time. The NVIDIA driver
alone does not provide those — they ship separately, and the usual way to get
them without a system-wide CUDA Toolkit install is the nvidia-*-cu12 wheels,
which drop their DLLs under site-packages/nvidia/<lib>/bin.

Windows does not search site-packages for DLLs, so without this the GPU path
fails at model construction with:

    RuntimeError: Library cublas64_12.dll is not found or cannot be loaded

which reads like a broken CUDA installation rather than a search-path problem.

Must run before faster_whisper is imported, hence a separate module imported at
the top of stt.py rather than a function called later. os.add_dll_directory is
the supported mechanism on Python 3.8+; PATH is also updated because
CTranslate2 loads some libraries through paths that do not consult the
add_dll_directory list.

No-op on non-Windows: Linux resolves these through the loader's own search
path, and macOS has no CUDA.
"""

import os
import sys
from pathlib import Path


def register_cuda_libraries() -> list[str]:
    """Add every bundled NVIDIA library directory to the DLL search path."""
    if sys.platform != "win32":
        return []

    added: list[str] = []

    # Frozen build. `nvidia` is a namespace package with no code of its own, so
    # it does not survive freezing and there is no __path__ to walk -- the
    # spec flattens the DLLs beside the exe instead, and this is where they
    # are. PyInstaller already puts this directory on the search path; the
    # PATH entry is added as well because CTranslate2 loads some of these
    # through paths that do not consult the add_dll_directory list.
    if getattr(sys, "frozen", False):
        bundle = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        try:
            os.add_dll_directory(str(bundle))
            os.environ["PATH"] = f"{bundle}{os.pathsep}{os.environ.get('PATH', '')}"
            added.append(str(bundle))
        except OSError:
            pass
        return added

    try:
        import nvidia
    except ImportError:
        return added

    # `nvidia` is a namespace package: the wheels ship no __init__.py so each
    # library lands in a shared namespace and __file__ is None. Its __path__
    # holds the real directories, and there can be more than one.
    roots = [Path(p) for p in getattr(nvidia, "__path__", [])]

    for root in roots:
        for lib_dir in sorted(root.glob("*/bin")):
            if not lib_dir.is_dir() or str(lib_dir) in added:
                continue
            try:
                os.add_dll_directory(str(lib_dir))
            except OSError:
                continue
            os.environ["PATH"] = f"{lib_dir}{os.pathsep}{os.environ.get('PATH', '')}"
            added.append(str(lib_dir))

    return added


REGISTERED = register_cuda_libraries()
