"""Local DeepSeek settings. Secrets are never stored in plaintext or in Git."""
import ctypes
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("STRIDE_COACH_DATA_DIR", str(ROOT / "save" / "rehab_agent")))
DEFAULT_MODEL = "deepseek-flash"


def _dpapi(data, protect):
    if os.name != "nt":
        raise RuntimeError("Use DEEPSEEK_API_KEY on this platform")
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    function = library.CryptProtectData if protect else library.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    # CRYPTPROTECT_UI_FORBIDDEN. Encryption is bound to the current Windows user.
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError("Windows credential encryption failed")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def save_key(key, directory=DATA_DIR):
    key = key.strip()
    if not key.startswith("sk-") or len(key) < 20 or any(c.isspace() for c in key):
        raise ValueError("Invalid DeepSeek key format")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "deepseek_key.dpapi").write_bytes(_dpapi(key.encode(), True))


def load_key(directory=DATA_DIR):
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    path = Path(directory) / "deepseek_key.dpapi"
    return _dpapi(path.read_bytes(), False).decode() if path.is_file() else ""


def settings(directory=DATA_DIR):
    path = Path(directory) / "model.json"
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return {"model": os.environ.get("STRIDE_COACH_MODEL", config.get("model", DEFAULT_MODEL)),
            "base_url": "https://api.deepseek.com"}


def save_model(model, directory=DATA_DIR):
    if not model.strip() or len(model) > 100:
        raise ValueError("Model name is required")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.json").write_text(json.dumps({"model": model.strip()}), encoding="utf-8")
