"""
rami_core.py  —  Rami Desktop Assistant core backend
All business logic: config, logging, STT (faster-whisper + Vosk fallback),
TTS (edge-tts), Ollama streaming, SQLite memory, command router.
"""

import asyncio
import base64
import ctypes
import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import winreg
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import numpy as np
import sounddevice as sd

# ── faster-whisper ─────────────────────────────────────────────────────────
try:
    from faster_whisper import WhisperModel
    FASTER_WHISPER_AVAILABLE = True
except ImportError:
    WhisperModel = None
    FASTER_WHISPER_AVAILABLE = False

try:
    import torch
except ImportError:
    torch = None

# ── Vosk fallback STT ──────────────────────────────────────────────────────
try:
    from vosk import KaldiRecognizer, Model as VoskModel, SetLogLevel
    SetLogLevel(-1)
    VOSK_AVAILABLE = True
except ImportError:
    KaldiRecognizer = None
    VoskModel = None
    VOSK_AVAILABLE = False

# ───────────────────────────────────────────────────────────────────────────
APP_DIR        = Path(__file__).resolve().parent
CONFIG_PATH    = APP_DIR / "assistant_config.json"
LOG_PATH       = APP_DIR / "rami_assistant.log"
DEBUG_LOG_PATH = APP_DIR / "rami_debug.log"
MODELS_DIR     = APP_DIR / "models"
MEMORY_DB_PATH = APP_DIR / "rami_memory.db"
OLLAMA_API     = "http://127.0.0.1:11434/api/chat"
OLLAMA_TAGS    = "http://127.0.0.1:11434/api/tags"
OLLAMA_EXE     = Path(r"C:\Users\Rami\Apps\Ollama\ollama.exe")
MUTEX_NAME     = "Local\\RamiAssistantV2"
USER_HOME      = Path.home()

START_MENU_DIRS = [
    USER_HOME / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"),
]
SPECIAL_FOLDERS = {
    "desktop":   USER_HOME / "Desktop",
    "documents": USER_HOME / "Documents",
    "downloads": USER_HOME / "Downloads",
    "pictures":  USER_HOME / "Pictures",
    "videos":    USER_HOME / "Videos",
    "music":     USER_HOME / "Music",
    "home":      USER_HOME,
}
AUTO_TTS_VOICE = "Automatic (match language)"
VISION_MODEL_PLACEHOLDER = "(none installed - run: ollama pull llava:7b)"
PREFERRED_INPUT_APIS = ("Windows WASAPI", "Windows DirectSound", "Windows WDM-KS")
VOICE_SAMPLES = {
    "ar-EG-SalmaNeural":  "اهلا، أنا رامي. جاهزة أساعدك على الكمبيوتر.",
    "ar-EG-ShakirNeural": "اهلا، أنا رامي. جاهز أساعدك على الكمبيوتر.",
    "en-US-AriaNeural":   "Hi, I'm Rami. Ready to help you on your PC.",
    "en-US-JennyNeural":  "Hi, I'm Rami. Ready to help you on your PC.",
}
_LEGACY_TTS_CHOICES = set(VOICE_SAMPLES.keys())
KNOWN_URLS = {
    "youtube":   ["youtube", "يوتيوب"],
    "gmail":     ["gmail", "email", "mail", "جي ميل", "جيميل", "الايميل"],
    "google":    ["google", "جوجل"],
    "facebook":  ["facebook", "فيسبوك"],
    "instagram": ["instagram", "انستجرام"],
    "x":         ["twitter", "x", "تويتر"],
    "whatsapp":  ["whatsapp", "واتساب", "واتس"],
    "chatgpt":   ["chatgpt", "شات جي بي تي", "chat gpt"],
    "github":    ["github", "جيتهاب", "git hub"],
    "netflix":   ["netflix", "نتفلكس"],
    "spotify":   ["spotify", "سبوتيفاي"],
}
URL_VALUES = {
    "youtube":   "https://www.youtube.com",
    "gmail":     "https://mail.google.com",
    "google":    "https://www.google.com",
    "facebook":  "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "x":         "https://x.com",
    "whatsapp":  "https://web.whatsapp.com",
    "chatgpt":   "https://chatgpt.com",
    "github":    "https://github.com",
    "netflix":   "https://www.netflix.com",
    "spotify":   "https://open.spotify.com",
}
KNOWN_APPS = [
    {"name": "Notepad",       "aliases": ["notepad", "notes", "memo", "المفكره", "المفكرة", "نوت باد"], "candidates": ["notepad.exe"]},
    {"name": "Calculator",    "aliases": ["calculator", "calc", "اله حاسبه", "الاله الحاسبه", "الحاسبه"], "candidates": ["calc.exe"]},
    {"name": "File Explorer", "aliases": ["file explorer", "explorer", "files", "الملفات", "فايل اكسبلورر"], "candidates": ["explorer.exe"]},
    {"name": "Settings",      "aliases": ["settings", "windows settings", "الاعدادات", "اعدادات"], "uri": "ms-settings:"},
    {"name": "Task Manager",  "aliases": ["task manager", "tasks", "مدير المهام", "التاسك مانجر"], "candidates": ["taskmgr.exe"]},
    {"name": "PowerShell",    "aliases": ["powershell", "power shell", "باور شيل"], "candidates": ["powershell.exe"]},
    {"name": "Terminal",      "aliases": ["cmd", "command prompt", "terminal", "ترمينال", "سي ام دي", "كوماند"], "candidates": ["wt.exe", "cmd.exe"]},
    {"name": "Edge",          "aliases": ["edge", "browser", "internet", "متصفح", "ايدج"], "candidates": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]},
    {"name": "Chrome",        "aliases": ["chrome", "google chrome", "كروم"], "candidates": [r"C:\Program Files\Google\Chrome\Application\chrome.exe"]},
    {"name": "VS Code",       "aliases": ["vscode", "visual studio code", "code", "في اس كود", "فيسكود"], "candidates": ["code.cmd", r"C:\Users\Rami\AppData\Local\Programs\Microsoft VS Code\Code.exe"]},
    {"name": "Spotify",       "aliases": ["spotify", "سبوتيفاي"], "candidates": [r"C:\Users\Rami\AppData\Roaming\Spotify\Spotify.exe"]},
    {"name": "Paint",         "aliases": ["paint", "رسام", "الرسام"], "candidates": ["mspaint.exe"]},
    {"name": "Snipping Tool", "aliases": ["snip", "snipping", "screenshot tool", "سكرين شوت", "لقطة الشاشة"], "candidates": ["SnippingTool.exe"]},
]
OPEN_VERBS   = ["open","launch","start","run","show","browse","go to",
                "افتح","افتحي","شغل","شغلي","وريني","ورينى","ادخل","روح","روحني","روحلى","فتح"]
OPEN_FILLERS = ["please","the","my","a","an","for me","folder","file","website","app","program",
                "لو سمحت","من فضلك","لي","لى","ليا","المجلد","الملف","البرنامج","التطبيق","الموقع"]
PAUSE_WORDS       = ["stop listening","pause listening","sleep now","نامي","وقفي سماع","اسكتي","بطل استمع"]
TIME_WORDS        = ["what time","time is it","الساعة كام","الوقت كام","الساعه كام","كام الساعة"]
DATE_WORDS        = ["what date","what day","التاريخ ايه","النهارده كام","ايه التاريخ","انهي يوم"]
VOLUME_UP_WORDS   = ["volume up","louder","sound up","رفع الصوت","صوت اعلى","اعلى صوت"]
VOLUME_DOWN_WORDS = ["volume down","quieter","sound down","خفض الصوت","صوت اخفض","اخفض صوت"]
VOLUME_MUTE_WORDS = ["mute","silence","quiet","اسكت","صامت","كتم الصوت","كتم"]
SCREENSHOT_WORDS  = ["screenshot","screen shot","take a screenshot","لقطة شاشة","صور الشاشة","سكرين"]
REMEMBER_WORDS    = ["remember this","note this","save this","remember that","اتذكر","احفظ","خد بالك","دون"]
RECALL_WORDS      = ["what are my notes","show notes","my notes","what did i say","recall",
                     "do you remember","remind me","show reminders","ايه اللي قلته","فاكر",
                     "بتفتكر","ايه ملاحظاتي","ورني ملاحظاتي"]
FORGET_WORDS      = ["forget","delete note","امسح","انسى","امسح الملاحظة"]
LOCK_WORDS        = ["lock pc","lock computer","lock screen","قفل الشاشة","قفل الكمبيوتر"]
SLEEP_PC_WORDS    = ["sleep pc","sleep computer","put to sleep","نوم الجهاز","وضع السكون"]
CLIPBOARD_WORDS   = ["clipboard","what did i copy","ايه اللي نسخته","الكليبورد","اللي في الكليبورد"]
VISION_WORDS      = ["look at my screen","what do you see","see my screen",
                     "analyze my screen","what's on my screen","describe my screen",
                     "what is on screen","screen analysis"]
ASSIST_KEYWORDS   = ["summarize this","translate this","explain this","rewrite this",
                     "use this","this text","what i copied","ترجم ده","لخص ده","وضح ده","اشرح ده"]
SKIP_DIRS = {".git",".venv","__pycache__","node_modules","AppData","Windows",
             "Program Files","Program Files (x86)"}

# PowerShell: specific PC-info phrases (conservative — avoids open/find false positives)
PS_DETECT_WORDS = [
    "running processes","disk space","ip address","what is my ip","system info",
    "what version","what files","list files","how much ram","cpu usage",
    "network adapter","installed apps","what programs","free space",
    "computer name","os version","/ps ",
]
# Dangerous PS patterns requiring confirmation
PS_DANGEROUS = [
    "remove-item"," ri "," del ","delete","format-","set-acl","new-item",
    "write-file","invoke-expression"," iex ","stop-computer",
    "restart-computer","disable-","enable-",
]


# ── Single instance ─────────────────────────────────────────────────────────

def acquire_single_instance():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:
        return None
    return mutex


# ── Config ──────────────────────────────────────────────────────────────────

def build_default_config():
    return {
        "assistant_name": "Rami",
        "language": "en-US",
        "voice": AUTO_TTS_VOICE,
        "wake_phrases": ["rami", "hey rami"],
        "ollama_model": "",
        "speak_replies": True,
        "listen_on_startup": False,
        "listen_timeout_seconds": 10,
        "context_turns": 6,
        "input_device_name": "",
        "input_device_index": -1,
        "input_device_api": "",
        "whisper_model": "base",
        "whisper_language": "en",
        "vision_model": "",
        "search_roots": [
            str(SPECIAL_FOLDERS["desktop"]),
            str(SPECIAL_FOLDERS["documents"]),
            str(SPECIAL_FOLDERS["downloads"]),
        ],
        "workspace_root": str(SPECIAL_FOLDERS["desktop"]),
    }


REMOVED_KEYS = {
    "cloud_enabled","cloud_provider","cloud_model","cloud_reasoning_effort",
    "cloud_timeout_seconds","cloud_api_key",
    "room_presence_enabled","room_presence_grace_seconds",
}


def load_config():
    defaults = build_default_config()
    current = {}
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            current = {k: v for k, v in raw.items() if k not in REMOVED_KEYS}
        except Exception:
            pass
    config = {**defaults, **current}
    vision_text = config.get("vision_model", "").strip().lower()
    if "none installed" in vision_text and "ollama pull llava" in vision_text:
        config["vision_model"] = ""
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config


def save_config(config):
    cleaned = {k: v for k, v in config.items() if k not in REMOVED_KEYS}
    vision_text = cleaned.get("vision_model", "").strip().lower()
    if "none installed" in vision_text and "ollama pull llava" in vision_text:
        cleaned["vision_model"] = ""
    CONFIG_PATH.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return cleaned


# ── Logging ─────────────────────────────────────────────────────────────────

def setup_logging():
    logger = logging.getLogger("rami")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def write_debug(msg):
    """Append a line to rami_debug.log."""
    try:
        with open(str(DEBUG_LOG_PATH), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] {msg}\n")
    except Exception:
        pass


# ── Device helpers ──────────────────────────────────────────────────────────

def find_device_index(name, api="Windows WASAPI"):
    """Find input device integer index by name + host API. Returns int or None."""
    if not name:
        return None
    try:
        devices = sd.query_devices()
        host_apis = sd.query_hostapis()
        api_names = {i: ha["name"] for i, ha in enumerate(host_apis)}
        name_lower = name.lower()
        api_lower = api.lower()
        # First: exact name + WASAPI
        for i, d in enumerate(devices):
            if int(d.get("max_input_channels", 0)) < 1:
                continue
            d_name = str(d.get("name", "")).lower()
            d_api = api_names.get(d.get("hostapi", -1), "").lower()
            if name_lower in d_name and api_lower in d_api:
                return i
        # Fallback: any device with matching name
        for i, d in enumerate(devices):
            if int(d.get("max_input_channels", 0)) < 1:
                continue
            d_name = str(d.get("name", "")).lower()
            if name_lower in d_name:
                return i
    except Exception:
        pass
    return None


def list_input_devices():
    """Return list of (index, display_name) tuples for all input devices."""
    result = []
    try:
        devices = sd.query_devices()
        host_apis = sd.query_hostapis()
        api_names = {i: ha["name"] for i, ha in enumerate(host_apis)}
        for i, d in enumerate(devices):
            ch = int(d.get("max_input_channels", 0))
            if ch < 1:
                continue
            d_name = str(d.get("name", "")).strip()
            d_api = api_names.get(d.get("hostapi", -1), "")
            result.append((i, f"{i}: {d_name} [{d_api}] {ch}ch"))
    except Exception:
        pass
    return result


def probe_input_device(index, sample_rate=16_000, block_size=4_000):
    """Return True if an input device can open with the app's capture settings."""
    try:
        info = sd.query_devices(index, "input")
        n_channels = max(1, int(info.get("max_input_channels", 1)))
        with sd.RawInputStream(
            samplerate=sample_rate,
            blocksize=block_size,
            dtype="int16",
            channels=n_channels,
            device=index,
            callback=lambda indata, frames, time_info, status: None,
        ):
            time.sleep(0.15)
        return True
    except Exception:
        return False


def find_working_device_index(name, preferred_apis=PREFERRED_INPUT_APIS, required_api=None):
    """Return the first matching input device that actually opens."""
    if not name:
        return None
    try:
        devices = sd.query_devices()
        host_apis = sd.query_hostapis()
        api_names = {i: ha["name"] for i, ha in enumerate(host_apis)}
        name_lower = name.lower()
        candidates = []
        api_preferences = [required_api] if required_api else list(preferred_apis)
        for pref_rank, api_name in enumerate(api_preferences):
            api_lower = api_name.lower()
            for i, d in enumerate(devices):
                if int(d.get("max_input_channels", 0)) < 1:
                    continue
                d_name = str(d.get("name", "")).lower()
                d_api = api_names.get(d.get("hostapi", -1), "").lower()
                if name_lower in d_name and api_lower in d_api:
                    candidates.append((pref_rank, i))
        if not required_api:
            for i, d in enumerate(devices):
                if int(d.get("max_input_channels", 0)) < 1:
                    continue
                d_name = str(d.get("name", "")).lower()
                if name_lower in d_name and all(existing != i for _, existing in candidates):
                    candidates.append((len(api_preferences), i))
        for _, idx in sorted(candidates):
            if probe_input_device(idx):
                return idx
    except Exception:
        pass
    return None


def describe_input_device(index):
    """Return name/api/channel metadata for an input device index."""
    try:
        info = sd.query_devices(index, "input")
        host_apis = sd.query_hostapis()
        api_idx = int(info.get("hostapi", -1))
        api_name = host_apis[api_idx]["name"] if api_idx >= 0 else ""
        return {
            "name": str(info.get("name", "")).strip(),
            "api": api_name,
            "channels": int(info.get("max_input_channels", 0)),
        }
    except Exception:
        return {}


def list_local_tts_voices():
    """Enumerate installed Windows SAPI voices without initializing pyttsx3 outside the worker."""
    seen = []
    registry_paths = [
        r"SOFTWARE\Microsoft\Speech\Voices\Tokens",
        r"SOFTWARE\WOW6432Node\Microsoft\SPEECH\Voices\Tokens",
    ]
    for path in registry_paths:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as root:
                idx = 0
                while True:
                    try:
                        subkey_name = winreg.EnumKey(root, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        with winreg.OpenKey(root, subkey_name) as subkey:
                            voice_name = winreg.QueryValueEx(subkey, "")[0]
                    except OSError:
                        voice_name = subkey_name
                    if voice_name and voice_name not in seen:
                        seen.append(voice_name)
        except OSError:
            continue
    return seen


def normalize_tts_voice_choice(value):
    value = (value or "").strip()
    if not value or value in _LEGACY_TTS_CHOICES:
        return AUTO_TTS_VOICE
    installed = list_local_tts_voices()
    if any(value.lower() == voice.lower() for voice in installed):
        return next(voice for voice in installed if value.lower() == voice.lower())
    return AUTO_TTS_VOICE


def list_tts_voice_choices():
    return [AUTO_TTS_VOICE, *list_local_tts_voices()]


def sample_text_for_voice(voice_choice="", language="en-US"):
    lang = (language or "").lower()
    if lang.startswith("ar") or (voice_choice or "") in {"ar-EG-SalmaNeural", "ar-EG-ShakirNeural"}:
        return "اهلا، انا رامي. جاهز اساعدك على الكمبيوتر."
    return "Hi, I'm Rami. Ready to help you on your PC."


# ── Ollama helpers ──────────────────────────────────────────────────────────

def query_ollama_models():
    """Query installed Ollama models. Returns list of model name strings."""
    try:
        resp = urllib.request.urlopen(OLLAMA_TAGS, timeout=3)
        data = json.loads(resp.read().decode("utf-8"))
        return [m["name"] for m in data.get("models", [])]
    except Exception:
        return []


_OSS_TTS_HAS_ESPEAK = importlib.util.find_spec("espeakng_loader") is not None
_OSS_TTS_HAS_CHATTERBOX = importlib.util.find_spec("chatterbox.mtl_tts") is not None
_OSS_TTS_AVAILABLE = _OSS_TTS_HAS_ESPEAK or _OSS_TTS_HAS_CHATTERBOX


# ── Startup diagnostics ─────────────────────────────────────────────────────

def run_startup_diagnostics(config):
    """Run startup checks. Returns list of (label, ok, detail) tuples."""
    checks = []
    write_debug("[STARTUP CHECK]")

    # Mic device
    mic_name = config.get("input_device_name", "")
    saved_idx = int(config.get("input_device_index", -1) or -1)
    mic_idx = saved_idx if saved_idx >= 0 and probe_input_device(saved_idx) else None
    if mic_idx is None and mic_name:
        mic_idx = find_working_device_index(mic_name)
    mic_ok = mic_idx is not None or not mic_name
    if mic_idx is not None:
        try:
            dev_info = sd.query_devices(mic_idx, 'input')
            ch = int(dev_info.get('max_input_channels', 1))
            detail = f"Index {mic_idx} — {mic_name} WASAPI, {ch} channels"
        except Exception:
            detail = f"Index {mic_idx} — {mic_name} WASAPI"
    elif not mic_name:
        detail = "Using system default"
    else:
        detail = f"NOT FOUND: {mic_name}"
    checks.append(("Mic device", mic_ok, detail))
    write_debug(f"Mic device: {detail} {'OK' if mic_ok else 'FAIL'}")

    # Ollama reachable — auto-start if needed
    ollama_ok = False
    try:
        urllib.request.urlopen(OLLAMA_TAGS, timeout=2).read()
        ollama_ok = True
    except Exception:
        pass
    if not ollama_ok and OLLAMA_EXE.exists():
        write_debug("Ollama not running — starting it now")
        subprocess.Popen([str(OLLAMA_EXE), "serve"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW
                         if hasattr(subprocess, "CREATE_NO_WINDOW") else 0)
        time.sleep(3)
        try:
            urllib.request.urlopen(OLLAMA_TAGS, timeout=4).read()
            ollama_ok = True
        except Exception:
            pass
    checks.append(("Ollama reachable", ollama_ok, "http://localhost:11434"))
    write_debug(f"Ollama reachable: {'OK' if ollama_ok else 'FAIL'}")

    # Models
    models = query_ollama_models() if ollama_ok else []
    models_detail = ", ".join(models[:5]) if models else "none — run: ollama pull qwen2.5"
    checks.append(("Models installed", bool(models), models_detail))
    write_debug(f"Models installed: {models}")

    # Selected model
    model = config.get("ollama_model", "")
    model_ok = model in models
    checks.append(("Selected model", model_ok, f"{model} {'OK' if model_ok else 'NOT FOUND in installed list'}"))
    write_debug(f"Selected model: {model} {'OK' if model_ok else 'FAIL'}")

    # Vision model llava
    llava_ok = any("llava" in m for m in models)
    checks.append(("Vision model (llava)", llava_ok,
                   "llava found" if llava_ok else "not installed — run: ollama pull llava"))
    write_debug(f"Vision model (llava): {'OK' if llava_ok else 'not installed'}")

    # Memory DB
    db_rows = 0
    try:
        if MEMORY_DB_PATH.exists():
            c = sqlite3.connect(str(MEMORY_DB_PATH))
            try:
                db_rows = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            except Exception:
                pass
            c.close()
    except Exception:
        pass
    db_detail = (f"{MEMORY_DB_PATH.name} — {db_rows} conversation rows"
                 if MEMORY_DB_PATH.exists() else f"{MEMORY_DB_PATH.name} — will be created")
    checks.append(("Memory DB", True, db_detail))
    write_debug(f"Memory DB: {db_detail}")

    # Phase 6: Workspace
    ws_root = config.get("workspace_root", str(SPECIAL_FOLDERS["desktop"]))
    ws_ok   = Path(ws_root).exists()
    ws_detail = ws_root if ws_ok else f"NOT FOUND: {ws_root}"
    checks.append(("Workspace", ws_ok, ws_detail))
    write_debug(f"Workspace: {ws_detail} {'OK' if ws_ok else 'FAIL'}")

    # Phase 6: Git
    branch, has_chg, is_repo = get_git_status(ws_root) if ws_ok else ('', False, False)
    if is_repo:
        git_detail = f"branch={branch}, {'changes present' if has_chg else 'clean'}"
        git_ok = True
    else:
        git_detail = "no .git found in workspace"
        git_ok = False
    checks.append(("Git", git_ok, git_detail))
    write_debug(f"Git: {git_detail}")

    # Phase 6: Coder model
    coder = next((m for m in models if any(k in m.lower() for k in CODER_MODEL_KEYS)), None)
    coder_ok = coder is not None
    checks.append(("Code model", coder_ok,
                   coder if coder_ok else "no coder model — routing to general model"))
    write_debug(f"Code model: {coder or 'none'}")

    # Phase 6: Code execution venv
    venv_ok = Path(VENV_PYTHON_EXE).exists()
    checks.append(("Code execution", venv_ok,
                   f"Python {VENV_PYTHON_EXE}" if venv_ok else f"NOT FOUND: {VENV_PYTHON_EXE}"))
    write_debug(f"Code execution: {'OK' if venv_ok else 'FAIL'}")

    # TTS engine
    tts_ok = _PYTTSX3_AVAILABLE
    checks.append(("TTS engine (pyttsx3)", tts_ok,
                   "pyttsx3 ready" if tts_ok else "NOT installed — run: pip install pyttsx3"))
    write_debug(f"TTS engine: {'OK' if tts_ok else 'FAIL'}")

    # Hotkey library
    try:
        import keyboard as _kb  # noqa: F401
        hk_ok = True
        hk_detail = "keyboard module available"
    except ImportError:
        hk_ok = False
        hk_detail = "NOT installed — hotkey disabled"
    checks.append(("Hotkey (keyboard)", hk_ok, hk_detail))
    write_debug(f"Hotkey: {hk_detail}")

    # System tray library
    try:
        import pystray as _pt  # noqa: F401
        tray_ok = True
        tray_detail = "pystray available"
    except ImportError:
        tray_ok = False
        tray_detail = "NOT installed — system tray disabled"
    checks.append(("System tray (pystray)", tray_ok, tray_detail))
    write_debug(f"System tray: {tray_detail}")

    return checks


def run_startup_diagnostics(config):
    """Run startup checks. Returns list of (label, ok, detail) tuples."""
    checks = []
    write_debug("[STARTUP CHECK]")

    mic_name = config.get("input_device_name", "")
    mic_idx = find_working_device_index(mic_name) if mic_name else None
    mic_ok = mic_idx is not None or not mic_name
    if mic_idx is not None:
        meta = describe_input_device(mic_idx)
        if meta:
            detail = f"Index {mic_idx} - {meta['name']} {meta['api']}, {meta['channels']} channels"
        else:
            detail = f"Index {mic_idx} - {mic_name}"
    elif not mic_name:
        detail = "Using system default"
    else:
        detail = f"NOT FOUND: {mic_name}"
    checks.append(("Mic device", mic_ok, detail))
    write_debug(f"Mic device: {detail} {'OK' if mic_ok else 'FAIL'}")

    ollama_ok = False
    try:
        urllib.request.urlopen(OLLAMA_TAGS, timeout=2).read()
        ollama_ok = True
    except Exception:
        pass
    if not ollama_ok and OLLAMA_EXE.exists():
        write_debug("Ollama not running - starting it now")
        subprocess.Popen(
            [str(OLLAMA_EXE), "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        time.sleep(3)
        try:
            urllib.request.urlopen(OLLAMA_TAGS, timeout=4).read()
            ollama_ok = True
        except Exception:
            pass
    checks.append(("Ollama reachable", ollama_ok, "http://localhost:11434"))
    write_debug(f"Ollama reachable: {'OK' if ollama_ok else 'FAIL'}")

    models = query_ollama_models() if ollama_ok else []
    models_detail = ", ".join(models[:5]) if models else "none - run: ollama pull qwen2.5"
    checks.append(("Models installed", bool(models), models_detail))
    write_debug(f"Models installed: {models}")

    model = config.get("ollama_model", "")
    model_ok = model in models
    checks.append(("Selected model", model_ok, f"{model} {'OK' if model_ok else 'NOT FOUND in installed list'}"))
    write_debug(f"Selected model: {model} {'OK' if model_ok else 'FAIL'}")

    llava_ok = any("llava" in m.lower() for m in models)
    checks.append(("Vision model (llava)", llava_ok, "llava found" if llava_ok else "not installed - run: ollama pull llava"))
    write_debug(f"Vision model (llava): {'OK' if llava_ok else 'not installed'}")

    db_rows = 0
    try:
        if MEMORY_DB_PATH.exists():
            c = sqlite3.connect(str(MEMORY_DB_PATH))
            try:
                db_rows = c.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            except Exception:
                pass
            c.close()
    except Exception:
        pass
    db_detail = (
        f"{MEMORY_DB_PATH.name} - {db_rows} conversation rows"
        if MEMORY_DB_PATH.exists()
        else f"{MEMORY_DB_PATH.name} - will be created"
    )
    checks.append(("Memory DB", True, db_detail))
    write_debug(f"Memory DB: {db_detail}")

    ws_root = config.get("workspace_root", str(SPECIAL_FOLDERS["desktop"]))
    ws_ok = Path(ws_root).exists()
    ws_detail = ws_root if ws_ok else f"NOT FOUND: {ws_root}"
    checks.append(("Workspace", ws_ok, ws_detail))
    write_debug(f"Workspace: {ws_detail} {'OK' if ws_ok else 'FAIL'}")

    branch, has_chg, is_repo = get_git_status(ws_root) if ws_ok else ("", False, False)
    if is_repo:
        git_detail = f"branch={branch}, {'changes present' if has_chg else 'clean'}"
        git_ok = True
    else:
        git_detail = "no .git found in workspace"
        git_ok = False
    checks.append(("Git", git_ok, git_detail))
    write_debug(f"Git: {git_detail}")

    coder = next((m for m in models if any(k in m.lower() for k in CODER_MODEL_KEYS)), None)
    coder_ok = coder is not None
    checks.append(("Code model", coder_ok, coder if coder_ok else "no coder model - routing to general model"))
    write_debug(f"Code model: {coder or 'none'}")

    venv_ok = Path(VENV_PYTHON_EXE).exists()
    checks.append(("Code execution", venv_ok, f"Python {VENV_PYTHON_EXE}" if venv_ok else f"NOT FOUND: {VENV_PYTHON_EXE}"))
    write_debug(f"Code execution: {'OK' if venv_ok else 'FAIL'}")

    tts_ok = True
    tts_detail = "Windows speech fallback ready"
    checks.append(("TTS engine", tts_ok, tts_detail))
    write_debug(f"TTS engine: {'OK' if tts_ok else 'FAIL'}")

    try:
        import keyboard as _kb  # noqa: F401
        hk_ok = True
        hk_detail = "keyboard module available"
    except ImportError:
        hk_ok = False
        hk_detail = "NOT installed - hotkey disabled"
    checks.append(("Hotkey (keyboard)", hk_ok, hk_detail))
    write_debug(f"Hotkey: {hk_detail}")

    try:
        import pystray as _pt  # noqa: F401
        tray_ok = True
        tray_detail = "pystray available"
    except ImportError:
        tray_ok = False
        tray_detail = "NOT installed - system tray disabled"
    checks.append(("System tray (pystray)", tray_ok, tray_detail))
    write_debug(f"System tray: {tray_detail}")

    return checks


# ── PowerShell tool ─────────────────────────────────────────────────────────

def is_powershell_safe(cmd):
    cmd_lower = cmd.lower()
    for p in PS_DANGEROUS:
        if p in cmd_lower:
            return False
    return True


def run_powershell(cmd, timeout=15):
    """Run a PowerShell command. Returns stdout capped at 4000 chars."""
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        write_debug(f"PS exit_code={result.returncode} cmd={cmd[:80]!r}")
        out = result.stdout[:4000] if result.stdout else ""
        err = result.stderr[:500] if result.stderr else ""
        if out.strip():
            return out.strip()
        if err.strip():
            return f"Error: {err.strip()}"
        return "(no output)"
    except subprocess.TimeoutExpired:
        return "PowerShell command timed out after 15 seconds."
    except Exception as exc:
        return f"PowerShell error: {exc}"


# ── Vision ──────────────────────────────────────────────────────────────────

def capture_screen_base64():
    """Capture primary screen, return as base64 JPEG string or None on failure."""
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab()
        w, h = img.size
        if w > 1280:
            img = img.resize((1280, int(h * 1280 / w)))
        with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg") as f:
            tmp = f.name
        img.save(tmp, "JPEG", quality=75)
        with open(tmp, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return b64
    except Exception as exc:
        write_debug(f"Screen capture failed: {exc}")
        return None


# ── Text helpers ─────────────────────────────────────────────────────────────

def normalize_text(text):
    tr = str.maketrans({"أ":"ا","إ":"ا","آ":"ا","ى":"ي","ؤ":"و","ئ":"ي","ة":"ه","_":" "})
    text = (text or "").lower().translate(tr)
    text = re.sub(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]", "", text)
    text = re.sub(r"[^\w\s:/\\.-]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def matches_any(text, phrases):
    norm = normalize_text(text)
    return any(normalize_text(p) in norm for p in phrases)


def ensure_url(u):
    return u if u.startswith(("http://", "https://")) else f"https://{u}"


# ── Memory (SQLite) ──────────────────────────────────────────────────────────

class RamiMemory:
    def __init__(self, logger):
        self.logger = logger
        self.conn = sqlite3.connect(str(MEMORY_DB_PATH), check_same_thread=False)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        with self._lock:
            cur = self.conn.cursor()
            cur.executescript("""
                CREATE TABLE IF NOT EXISTS notes (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    content   TEXT NOT NULL,
                    created   TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    role      TEXT NOT NULL,
                    content   TEXT NOT NULL,
                    ts        TEXT NOT NULL
                );
            """)
            self.conn.commit()

    def save_note(self, content):
        with self._lock:
            self.conn.execute(
                "INSERT INTO notes (content, created) VALUES (?, ?)",
                (content.strip(), datetime.now().isoformat())
            )
            self.conn.commit()

    def get_notes(self, limit=20):
        with self._lock:
            rows = self.conn.execute(
                "SELECT content, created FROM notes ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return rows

    def delete_last_note(self):
        with self._lock:
            row = self.conn.execute("SELECT id FROM notes ORDER BY id DESC LIMIT 1").fetchone()
            if row:
                self.conn.execute("DELETE FROM notes WHERE id = ?", (row[0],))
                self.conn.commit()
                return True
        return False

    def delete_all_notes(self):
        with self._lock:
            self.conn.execute("DELETE FROM notes")
            self.conn.commit()

    def save_exchange(self, user, assistant):
        ts = datetime.now().isoformat()
        with self._lock:
            self.conn.execute("INSERT INTO conversations (role,content,ts) VALUES (?,?,?)", ("user", user, ts))
            self.conn.execute("INSERT INTO conversations (role,content,ts) VALUES (?,?,?)", ("assistant", assistant, ts))
            self.conn.commit()
        with self._lock:
            self.conn.execute("""
                DELETE FROM conversations WHERE id NOT IN
                (SELECT id FROM conversations ORDER BY id DESC LIMIT 200)
            """)
            self.conn.commit()

    def get_recent_summary(self, turns=3):
        with self._lock:
            rows = self.conn.execute(
                "SELECT role, content FROM conversations ORDER BY id DESC LIMIT ?",
                (turns * 2,)
            ).fetchall()
        if not rows:
            return ""
        rows.reverse()
        lines = [f"{'You' if r[0]=='user' else 'Rami'}: {r[1]}" for r in rows]
        return "\n".join(lines)

    def get_recent_conversations(self, limit=20):
        with self._lock:
            rows = self.conn.execute(
                "SELECT role, content, ts FROM conversations ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()
        rows.reverse()
        return rows

    def search_conversations(self, query):
        with self._lock:
            rows = self.conn.execute(
                "SELECT role, content, ts FROM conversations WHERE content LIKE ? ORDER BY id DESC LIMIT 20",
                (f"%{query}%",)
            ).fetchall()
        return rows

    def clear_conversations(self):
        with self._lock:
            self.conn.execute("DELETE FROM conversations")
            self.conn.commit()

    def get_relevant_context(self, user_text, n=2):
        """Find top-n relevant past user messages for context injection."""
        words = normalize_text(user_text).split()
        sig_words = [w for w in words if len(w) > 4][:4]
        if not sig_words:
            return ""
        results = []
        for word in sig_words:
            with self._lock:
                rows = self.conn.execute(
                    "SELECT content FROM conversations WHERE role='user' AND content LIKE ? LIMIT 2",
                    (f"%{word}%",)
                ).fetchall()
            results.extend(r[0] for r in rows)
        seen = set()
        unique = []
        for r in results:
            if r not in seen and r != user_text:
                seen.add(r)
                unique.append(r)
                if len(unique) >= n:
                    break
        if not unique:
            return ""
        return " | ".join(unique)[:300]

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


# Backward-compatible alias
ZakiMemory = RamiMemory


# ── TTS (pyttsx3 dedicated worker thread) ────────────────────────────────────
#
# Rule: only _tts_worker_loop() may ever call pyttsx3.  Every other thread
# puts plain text strings into _TTS_QUEUE.  SpeechOutput.speak() is the
# public API; it enqueues the text and returns immediately.
#
_TTS_QUEUE: queue.Queue = queue.Queue()
_TTS_VOICE_NAME: str = AUTO_TTS_VOICE
_TTS_LANGUAGE: str = "en-US"

_PYTTSX3_AVAILABLE = False
try:
    import pyttsx3 as _pyttsx3_module
    _PYTTSX3_AVAILABLE = True
except ImportError:
    _pyttsx3_module = None


def _voice_text(voice_obj):
    return f"{getattr(voice_obj, 'name', '')} {getattr(voice_obj, 'id', '')}".strip().lower()


def _resolve_tts_voice(voices, requested_voice="", language="en-US"):
    requested = normalize_tts_voice_choice(requested_voice)
    if requested != AUTO_TTS_VOICE:
        for voice_obj in voices:
            if requested.lower() in _voice_text(voice_obj):
                return voice_obj

    lang = (language or "").lower()
    if lang.startswith("ar"):
        arabic_markers = ("arabic", "ar-", "ar_", "hoda", "naayf", "salma", "shakir")
        for voice_obj in voices:
            if any(marker in _voice_text(voice_obj) for marker in arabic_markers):
                return voice_obj

    preferred_markers = ("zira", "david", "aria", "jenny", "hazel", "en-us", "english")
    for voice_obj in voices:
        if any(marker in _voice_text(voice_obj) for marker in preferred_markers):
            return voice_obj

    return voices[0] if voices else None


def _tts_worker_loop():
    """Single worker that owns the pyttsx3 engine for its whole lifetime."""
    if not _PYTTSX3_AVAILABLE:
        return
    try:
        engine = _pyttsx3_module.init()
        voices = engine.getProperty("voices") or []
        chosen = _resolve_tts_voice(voices, _TTS_VOICE_NAME, _TTS_LANGUAGE)
        current_voice_id = ""
        if chosen:
            engine.setProperty("voice", chosen.id)
            current_voice_id = chosen.id
        engine.setProperty("rate", 165)
        write_debug(f"TTS worker started. voice={chosen.name if chosen else 'default'}")
        available = ", ".join(getattr(v, "name", "") for v in voices if getattr(v, "name", ""))
        if available:
            write_debug(f"TTS voices available: {available}")
    except Exception as exc:
        write_debug(f"TTS worker init failed: {exc}")
        return

    while True:
        item = _TTS_QUEUE.get()
        if item is None:
            break
        if isinstance(item, dict):
            text = (item.get("text") or "").strip()
            requested_voice = item.get("voice") or _TTS_VOICE_NAME
            language = item.get("language") or _TTS_LANGUAGE
        else:
            text = str(item).strip()
            requested_voice = _TTS_VOICE_NAME
            language = _TTS_LANGUAGE
        if not text:
            continue
        try:
            chosen = _resolve_tts_voice(voices, requested_voice, language)
            if chosen and chosen.id != current_voice_id:
                engine.setProperty("voice", chosen.id)
                current_voice_id = chosen.id
                write_debug(f"TTS voice set to: {chosen.name}")
            write_debug(f"TTS speak queued: lang={language} voice={requested_voice or AUTO_TTS_VOICE} chars={len(text)}")
            engine.say(text)
            engine.runAndWait()
        except Exception as exc:
            write_debug(f"TTS speak error: {exc}")


def _start_tts_worker():
    t = threading.Thread(target=_tts_worker_loop, daemon=True, name="tts-worker")
    t.start()
    return t


class SpeechOutput:
    """Public TTS API. Enqueues text; the worker thread does the speaking."""

    def __init__(self, logger, voice_name: str = "", language: str = "en-US"):
        self.logger  = logger
        self.enabled = True
        self.voice_name = normalize_tts_voice_choice(voice_name)
        self.language = language or "en-US"
        global _TTS_VOICE_NAME
        global _TTS_LANGUAGE
        _TTS_VOICE_NAME = self.voice_name
        _TTS_LANGUAGE = self.language
        if not _PYTTSX3_AVAILABLE:
            self.logger.warning("pyttsx3 not installed — TTS disabled. Run: pip install pyttsx3")

    def configure(self, voice_name: str = "", language: str = "en-US"):
        self.voice_name = normalize_tts_voice_choice(voice_name)
        self.language = language or "en-US"
        global _TTS_VOICE_NAME
        global _TTS_LANGUAGE
        _TTS_VOICE_NAME = self.voice_name
        _TTS_LANGUAGE = self.language

    def stop(self):
        """Drain the queue (best-effort interrupt)."""
        while not _TTS_QUEUE.empty():
            try:
                _TTS_QUEUE.get_nowait()
            except Exception:
                break

    def speak(self, text, voice=""):
        """Thread-safe: just enqueue. Never calls pyttsx3 directly."""
        if not self.enabled or not _PYTTSX3_AVAILABLE or not text:
            return
        _TTS_QUEUE.put({
            "text": text[:600],
            "voice": normalize_tts_voice_choice(voice or self.voice_name),
            "language": self.language,
        })


# ── STT ──────────────────────────────────────────────────────────────────────

class WhisperSTT:
    """faster-whisper based transcription with VAD."""

    SILENCE_THRESHOLD  = 300
    SPEECH_THRESHOLD   = 500
    MIN_SPEECH_FRAMES  = 8
    MAX_RECORD_SECONDS = 12

    def __init__(self, model_name, language, logger, device_name=None):
        self.logger = logger
        self.language = language[:2] if language else "en"
        self.device_name = device_name
        self._model = None
        self._model_name = model_name or "base"
        self._load_lock = threading.Lock()
        self._device_kind = None

    def _cuda_is_usable(self):
        if torch is None:
            return False
        try:
            return bool(torch.cuda.is_available())
        except Exception:
            return False

    def _load_model(self, device_kind):
        if device_kind == "cuda":
            compute_type = "float16"
        else:
            compute_type = "int8"
        self._model = WhisperModel(self._model_name, device=device_kind, compute_type=compute_type)
        self._device_kind = device_kind
        self.logger.info("faster-whisper running on %s", "CUDA GPU" if device_kind == "cuda" else "CPU")

    def _ensure_model(self):
        with self._load_lock:
            if self._model is None:
                self.logger.info("Loading faster-whisper model: %s", self._model_name)
                if self._cuda_is_usable():
                    try:
                        self._load_model("cuda")
                        return
                    except Exception as exc:
                        self.logger.warning("CUDA Whisper load failed, falling back to CPU: %s", exc)
                self._load_model("cpu")

    def transcribe_audio(self, audio_np):
        self._ensure_model()
        try:
            segments, _ = self._model.transcribe(
                audio_np, language=self.language, beam_size=3, vad_filter=True)
            return " ".join(s.text for s in segments).strip()
        except Exception as exc:
            msg = str(exc).lower()
            if self._device_kind == "cuda" and any(
                token in msg for token in ("cublas", "cuda", "cudnn", "cannot be loaded")
            ):
                self.logger.warning("CUDA Whisper transcription failed, retrying on CPU: %s", exc)
                with self._load_lock:
                    self._model = None
                    self._device_kind = None
                    self._load_model("cpu")
                try:
                    segments, _ = self._model.transcribe(
                        audio_np, language=self.language, beam_size=3, vad_filter=True)
                    return " ".join(s.text for s in segments).strip()
                except Exception as retry_exc:
                    self.logger.warning("Whisper CPU retry failed: %s", retry_exc)
                    return ""
            self.logger.warning("Whisper transcription error: %s", exc)
            return ""


class VoskSTT:
    """Vosk streaming fallback STT."""

    def __init__(self, language, logger):
        self.logger = logger
        self.language = language
        self._models = {}

    def get_model(self):
        if self.language not in self._models:
            model_name = ("vosk-model-ar-mgb2-0.4"
                          if self.language.startswith("ar")
                          else "vosk-model-small-en-us-0.15")
            path = str(MODELS_DIR / model_name)
            self.logger.info("Loading Vosk model from %s", path)
            self._models[self.language] = VoskModel(path)
        return self._models[self.language]


# ── System Actions ────────────────────────────────────────────────────────────

def set_volume(delta):
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = cast(interface, POINTER(IAudioEndpointVolume))
        cur = volume.GetMasterVolumeLevelScalar()
        volume.SetMasterVolumeLevelScalar(max(0.0, min(1.0, cur + delta / 100.0)), None)
        return True
    except Exception:
        key = 175 if delta > 0 else 174
        script = f"$obj = New-Object -ComObject WScript.Shell; for($i=0;$i -lt {abs(delta)//2};$i++){{$obj.SendKeys([char]{key})}}"
        subprocess.run(["powershell", "-Command", script], capture_output=True)
        return True


def mute_volume():
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(interface, POINTER(IAudioEndpointVolume))
        vol.SetMute(not vol.GetMute(), None)
    except Exception:
        subprocess.run(["powershell", "-Command",
                        "$obj = New-Object -ComObject WScript.Shell; $obj.SendKeys([char]173)"],
                       capture_output=True)


def take_screenshot():
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path.home() / "Desktop" / f"screenshot_{ts}.png"
    cmd = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Add-Type -AssemblyName System.Drawing; "
        "$bmp = New-Object System.Drawing.Bitmap("
        "[System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Width,"
        "[System.Windows.Forms.Screen]::PrimaryScreen.Bounds.Height); "
        "$g = [System.Drawing.Graphics]::FromImage($bmp); "
        "$g.CopyFromScreen(0,0,0,0,$bmp.Size); "
        f"$bmp.Save('{out}'); $g.Dispose(); $bmp.Dispose()"
    )
    subprocess.run(["powershell", "-Command", cmd], capture_output=True)
    return out


def lock_pc():
    ctypes.windll.user32.LockWorkStation()


def sleep_pc():
    subprocess.run(
        ["powershell", "-Command",
         "Add-Type -Assembly System.Windows.Forms; "
         "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"],
        capture_output=True,
    )


def get_clipboard():
    try:
        import pyperclip
        return pyperclip.paste() or ""
    except Exception:
        return ""


def set_clipboard(text):
    try:
        import pyperclip
        pyperclip.copy(text)
    except Exception:
        pass


# ── Action result ─────────────────────────────────────────────────────────────

@dataclass
class ActionResult:
    handled:          bool
    reply:            str
    kind:             str  = "chat"
    # Phase 6 extras
    diff_lines:       list = field(default_factory=list)
    code_for_review:  str  = ""
    file_path:        str  = ""
    proposed_content: str  = ""
    context_files:    list = field(default_factory=list)
    active_model:     str  = ""
    exec_output:      str  = ""
    exec_stderr:      str  = ""


# ── Command router ────────────────────────────────────────────────────────────

class DesktopCommandRouter:
    def __init__(self, config, logger, memory,
                 on_stream_token=None, on_ps_status=None,
                 workspace_indexer=None):
        self.config           = config
        self.logger           = logger
        self.memory           = memory
        self.on_stream_token  = on_stream_token
        self.on_ps_status     = on_ps_status   # callback(bool) — True = PS running
        self.workspace_indexer: WorkspaceIndexer = workspace_indexer
        self.history          = []
        # Bug 3/4: cache installed models
        self._installed_models: list  = []
        self._models_checked_at: float = 0.0
        # Phase 6: active model tracking
        self.active_model: str = ""

    @property
    def use_arabic(self):
        return str(self.config.get("language", "")).startswith("ar")

    def say(self, en, ar=""):
        return (ar if ar else en) if self.use_arabic else en

    def update_config(self, config):
        self.config = config

    def _system_prompt(self):
        name = self.config.get("assistant_name", "Rami")
        lang = self.config.get("language", "en-US")
        recent = self.memory.get_recent_summary(turns=2)

        if str(lang).startswith("ar"):
            base = (
                f"أنت {name}، مساعد شخصي على ويندوز. "
                "بتتكلم بالعامية المصرية بس - مش فصحى أبداً. "
                "ردودك قصيرة وعملية وواضحة. "
                "لو المستخدم بيتكلم إنجليزي رد بإنجليزي."
            )
        else:
            base = (
                f"You are {name}, a helpful Windows desktop AI assistant. "
                "Always respond in English only. Never use Arabic or any other language "
                "regardless of what language the user writes in. "
                "Be concise, direct, and practical."
            )
        if recent:
            base += f"\n\nRecent conversation:\n{recent}"
        return base

    def _max_history(self):
        return max(2, int(self.config.get("context_turns", 6))) * 2

    def _append_history(self, user, reply):
        if not reply:
            return
        self.history.append({"role": "user", "content": user})
        self.history.append({"role": "assistant", "content": reply})
        self.history = self.history[-self._max_history():]
        self.memory.save_exchange(user, reply)

    def _get_installed_models(self):
        """Return cached list of installed Ollama models. Refreshes every 60 s."""
        now = time.time()
        if not self._installed_models or (now - self._models_checked_at) > 60:
            self._installed_models = query_ollama_models()
            self._models_checked_at = now
        return self._installed_models

    @property
    def _workspace_root(self) -> str:
        return self.config.get('workspace_root', str(USER_HOME / 'Desktop'))

    def _build_context_injection(self, user_text: str,
                                  clipboard_text: str = '',
                                  git_ctx: str = '',
                                  file_context: str = '') -> str:
        """
        Assemble augmented context from workspace search, memory, git, and clipboard.
        Respects CONTEXT_TOKEN_BUDGET by trimming lower-priority parts first.
        Priority: 4=git (keep last), 3=memory, 2=workspace, 1=clipboard (drop first).
        """
        parts = []

        # Git context — highest priority to keep
        if git_ctx:
            parts.append((4, git_ctx))

        # File context (for file read/edit) — high priority
        if file_context:
            parts.append((3, file_context))

        # Workspace code search — medium priority
        if self.workspace_indexer and self.workspace_indexer.file_count > 0:
            hits = self.workspace_indexer.search(user_text, limit=3)
            if hits:
                ws_blocks = []
                for path, fname, excerpt in hits:
                    lines = excerpt.splitlines()
                    n_start = 1  # rough; we don't track exact start line in excerpt
                    ws_blocks.append(
                        f'[Relevant code from {fname}]\n{excerpt}')
                if ws_blocks:
                    parts.append((2, '\n\n'.join(ws_blocks)))

        # Memory/past context — medium priority
        past = self.memory.get_relevant_context(user_text)
        if past:
            parts.append((3, f'[Relevant past context]\n{past}'))

        # Clipboard — lowest priority (drop first if budget tight)
        if clipboard_text and len(clipboard_text) > 20:
            clip_preview = clipboard_text[:3000]
            parts.append((1, f'[Clipboard content]\n{clip_preview}'))

        if not parts:
            return ''
        return trim_context_to_budget(parts)

    def _select_model_for_request(self, user_text: str, image_b64=None):
        """
        Route to the best model for this request.
        Returns (model_name: str, type_label: str).
        Falls back to general model if routing target unavailable.
        """
        installed = self._get_installed_models()
        if image_b64:
            return select_model_for_type('vision', installed, self.config)
        msg_type = classify_message(user_text)
        return select_model_for_type(msg_type, installed, self.config)

    def ensure_ollama_running(self):
        try:
            urllib.request.urlopen(OLLAMA_TAGS, timeout=2).read()
            return True
        except Exception:
            pass
        if OLLAMA_EXE.exists():
            subprocess.Popen([str(OLLAMA_EXE), "serve"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(2)
        try:
            urllib.request.urlopen(OLLAMA_TAGS, timeout=4).read()
            return True
        except Exception:
            return False

    def _chat_local_stream(self, user_text, image_b64=None,
                           extra_context: str = ''):
        if not self.ensure_ollama_running():
            return self.say("Could not reach the local model. Is Ollama running?",
                            "مش قادر أوصل للموديل المحلي دلوقتي.")

        # Phase 6: model routing
        model, model_label = self._select_model_for_request(user_text, image_b64)
        self.active_model = model or ''

        installed = self._get_installed_models()

        sys_prompt = self._system_prompt()
        messages = [{"role": "system", "content": sys_prompt}]
        messages.extend(self.history[-self._max_history():])
        write_debug(f"System prompt (first 200): {sys_prompt[:200]}")

        if image_b64:
            if model is None:
                msg = ("Vision requires a vision model. "
                       "Run: ollama pull llava:7b  in a terminal, then restart.")
                write_debug(f"Vision model not available")
                return msg
            messages.append({"role": "user", "content": user_text, "images": [image_b64]})
        else:
            if not model:
                return self.say(
                    "No model selected. Go to Settings and choose a model.",
                    "محدش بيتكلم — روح الإعدادات واختار موديل.")
            if installed and model not in installed:
                avail = ", ".join(installed[:5]) or "none"
                return self.say(
                    f"Model '{model}' is not installed. "
                    f"Go to Settings and select from: {avail}",
                    f"الموديل '{model}' مش موجود. اختار من الإعدادات: {avail}")
            # Inject augmented context (workspace + memory + git + clipboard)
            augmented = user_text
            if extra_context:
                augmented = f"{user_text}\n\n{extra_context}"
            messages.append({"role": "user", "content": augmented})

        payload = {"model": model, "messages": messages, "stream": True}
        write_debug(f"Ollama request: model={model} ({model_label}), user={user_text[:120]}")

        request = urllib.request.Request(
            OLLAMA_API,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        full_reply = []
        try:
            with urllib.request.urlopen(request, timeout=240) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    token = chunk.get("message", {}).get("content", "")
                    if token:
                        full_reply.append(token)
                        if self.on_stream_token:
                            self.on_stream_token(token)
                    if chunk.get("done"):
                        break
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            write_debug(f"Ollama HTTP {exc.code}: {body}")
            self.logger.warning("Ollama HTTP error %s: %s", exc.code, body)
            return self.say(f"Model HTTP error {exc.code}. See rami_debug.log.")
        except Exception as exc:
            self.logger.warning("Ollama streaming error: %s", exc)
            return self.say("Model error. Check rami_debug.log.")

        reply = "".join(full_reply).strip()
        if reply:
            self._append_history(user_text, reply)
            write_debug(f"Ollama reply: {reply[:120]}")
        return reply or self.say("No response from model.")

    # ── PowerShell intent ─────────────────────────────────────────────────────

    def _is_ps_intent(self, norm):
        return any(p in norm for p in PS_DETECT_WORDS)

    def _build_ps_command(self, norm):
        """Map natural-language query to a PowerShell command string or None."""
        if norm.startswith("/ps "):
            return norm[4:].strip()
        if "disk space" in norm or "free space" in norm:
            return ("Get-PSDrive -PSProvider FileSystem | "
                    "Select-Object Name, @{N='UsedGB';E={[math]::Round($_.Used/1GB,2)}}, "
                    "@{N='FreeGB';E={[math]::Round($_.Free/1GB,2)}} | Format-Table")
        if "ip address" in norm or "what is my ip" in norm:
            return ("Get-NetIPAddress -AddressFamily IPv4 | "
                    "Select-Object InterfaceAlias, IPAddress | Format-Table")
        if "running processes" in norm:
            return ("Get-Process | Sort-Object CPU -Descending | "
                    "Select-Object -First 15 Name, CPU, WorkingSet | Format-Table")
        if "os version" in norm or "what version" in norm:
            return ("(Get-WmiObject Win32_OperatingSystem).Caption + ' Build ' + "
                    "(Get-WmiObject Win32_OperatingSystem).BuildNumber")
        if "computer name" in norm:
            return "$env:COMPUTERNAME"
        if "what files" in norm or "list files" in norm:
            return ("Get-ChildItem $env:USERPROFILE\\Desktop | "
                    "Select-Object Name, LastWriteTime | Format-Table")
        if "installed apps" in norm or "what programs" in norm:
            return ("Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* | "
                    "Select-Object DisplayName, DisplayVersion | "
                    "Where-Object {$_.DisplayName} | Sort-Object DisplayName | "
                    "Select-Object -First 20 | Format-Table")
        if "how much ram" in norm:
            return ("Get-WmiObject Win32_ComputerSystem | "
                    "Select-Object @{N='TotalRAM_GB';E={[math]::Round($_.TotalPhysicalMemory/1GB,2)}}")
        if "network adapter" in norm:
            return "Get-NetAdapter | Select-Object Name, Status, MacAddress | Format-Table"
        if "system info" in norm:
            return ("$os = Get-WmiObject Win32_OperatingSystem; "
                    "$cs = Get-WmiObject Win32_ComputerSystem; "
                    "\"OS: $($os.Caption) | RAM: $([math]::Round($cs.TotalPhysicalMemory/1GB,2))GB | "
                    "CPU: $($cs.NumberOfLogicalProcessors) cores\"")
        return None

    # ── Main routing ──────────────────────────────────────────────────────────

    def route(self, user_text, on_ps_confirm=None,
              on_code_confirm=None, on_diff_confirm=None):
        norm = normalize_text(user_text)
        if not norm:
            return ActionResult(True, self.say("Didn't catch that.", "ماسمعتش بوضوح."))

        if matches_any(norm, TIME_WORDS):
            return ActionResult(True, self._time_reply(), kind="time")
        if matches_any(norm, DATE_WORDS):
            return ActionResult(True, self._date_reply(), kind="date")

        if matches_any(norm, PAUSE_WORDS):
            return ActionResult(True, self.say("Pausing listening.", "هوقف السماع دلوقتي."), kind="pause")
        if matches_any(norm, VOLUME_UP_WORDS):
            set_volume(20)
            return ActionResult(True, self.say("Volume up.", "رفعت الصوت."), kind="volume")
        if matches_any(norm, VOLUME_DOWN_WORDS):
            set_volume(-20)
            return ActionResult(True, self.say("Volume down.", "خفضت الصوت."), kind="volume")
        if matches_any(norm, VOLUME_MUTE_WORDS):
            mute_volume()
            return ActionResult(True, self.say("Muted.", "كتمت الصوت."), kind="volume")
        if matches_any(norm, SCREENSHOT_WORDS):
            take_screenshot()
            return ActionResult(True, self.say("Screenshot saved to Desktop."), kind="screenshot")
        if matches_any(norm, LOCK_WORDS):
            lock_pc()
            return ActionResult(True, self.say("Locking PC."), kind="system")
        if matches_any(norm, SLEEP_PC_WORDS):
            sleep_pc()
            return ActionResult(True, self.say("Going to sleep."), kind="system")

        # Vision — screen capture
        if matches_any(norm, VISION_WORDS):
            b64 = capture_screen_base64()
            if b64:
                reply = self._chat_local_stream(user_text, image_b64=b64)
            else:
                reply = self.say("Could not capture the screen. PIL may not support this display.")
            return ActionResult(False, reply, kind="vision")

        # Clipboard read
        if matches_any(norm, CLIPBOARD_WORDS):
            text = get_clipboard()
            if text:
                return ActionResult(True, self.say(f"Clipboard: {text[:200]}"), kind="clipboard")
            return ActionResult(True, self.say("Clipboard is empty."), kind="clipboard")

        # Notes — RECALL before REMEMBER
        if matches_any(norm, RECALL_WORDS):
            notes = self.memory.get_notes(5)
            if notes:
                lines = [f"- {n[0]}" for n in notes]
                reply = self.say("Your recent notes:\n" + "\n".join(lines))
            else:
                reply = self.say("No notes saved yet.")
            return ActionResult(True, reply, kind="memory")

        if matches_any(norm, REMEMBER_WORDS):
            note = self._extract_note_content(norm, REMEMBER_WORDS)
            if note:
                self.memory.save_note(note)
                return ActionResult(True, self.say(f"Noted: {note}"), kind="memory")
            return ActionResult(True, self.say("What should I remember?"), kind="memory")

        if matches_any(norm, FORGET_WORDS):
            deleted = self.memory.delete_last_note()
            return ActionResult(True,
                self.say("Deleted the last note.") if deleted else self.say("Nothing to delete."),
                kind="memory")

        # ── Phase 6: Traceback / error diagnosis (before open, to avoid path false positives)
        if detect_traceback(user_text):
            tb_ctx = get_code_context_from_traceback(user_text)
            prompt = (f"Diagnose this error and suggest a fix.\n\nTraceback:\n{user_text}\n\n"
                      + (tb_ctx if tb_ctx else ''))
            reply = self._chat_local_stream(prompt)
            ctx_files = []
            refs = parse_traceback(user_text)
            if refs:
                ctx_files = [Path(r[0]).name for r in refs]
            return ActionResult(False, reply, kind="diagnosis",
                                context_files=ctx_files, active_model=self.active_model)

        # ── Phase 6: Git commands ──────────────────────────────────────────────
        if matches_any(norm, GIT_STATUS_WORDS):
            ws = self._workspace_root
            git_out, err = run_git_command_safe(
                ['status', '--short'], ws) if 'status' in norm else \
                run_git_command_safe(['log', '--oneline', '-10'], ws) if 'log' in norm else \
                run_git_command_safe(['diff', '--stat'], ws)
            if err:
                return ActionResult(True, f"Git error: {err}", kind="git")
            reply = self._chat_local_stream(
                f"{user_text}\n\n[Git output]:\n{git_out}",
                extra_context='')
            return ActionResult(False, reply, kind="git", active_model=self.active_model)

        if matches_any(norm, GIT_COMMIT_WORDS):
            ws = self._workspace_root
            diff_out, _ = run_git_command_safe(['diff', 'HEAD'], ws)
            if not diff_out:
                diff_out, _ = run_git_command_safe(['diff', '--cached'], ws)
            if not diff_out:
                return ActionResult(True,
                    "No staged changes to commit. Stage your files with git add first.",
                    kind="git")
            commit_msg = self._chat_local_stream(
                f"Generate a conventional commit message for this diff. "
                f"Output only the commit message, nothing else.\n\n{diff_out[:4000]}")
            return ActionResult(True, commit_msg, kind="git_commit",
                                active_model=self.active_model)

        if matches_any(norm, GIT_UNDO_WORDS):
            return ActionResult(True,
                "⚠ To undo last commit, type 'yes' in the input box to confirm: "
                "git reset --soft HEAD~1",
                kind="git_undo")

        # ── Phase 6: Code execution intent ────────────────────────────────────
        if matches_any(norm, CODE_RUN_WORDS) or norm.startswith('/run'):
            code = extract_code_block(user_text)
            if code == user_text.strip():
                code = get_clipboard()
                if not code:
                    return ActionResult(True,
                        "Paste your code in ``` blocks, or copy it to clipboard first.",
                        kind="code_review")
            dangers = has_danger_imports(code)
            reply = "Review the code below before running it."
            if dangers:
                reply += f"\n\n⚠ Warning: code uses {', '.join(dangers)} — extra care needed."
            return ActionResult(False, reply, kind="code_review",
                                code_for_review=code, active_model=self.active_model)

        # ── Phase 6: File read intent ──────────────────────────────────────────
        if matches_any(norm, FILE_READ_WORDS):
            fp = extract_file_path_from_text(user_text, self._workspace_root)
            if fp:
                content, err = read_file_content(fp)
                if err:
                    return ActionResult(True, f"Could not read file: {err}", kind="file_read")
                ctx, names = assemble_file_context(fp, self._workspace_root)
                reply = self._chat_local_stream(user_text, extra_context=ctx)
                return ActionResult(False, reply, kind="file_read",
                                    file_path=fp, context_files=names,
                                    active_model=self.active_model)

        # ── Phase 6: File edit intent ──────────────────────────────────────────
        if matches_any(norm, FILE_EDIT_WORDS):
            fp = extract_file_path_from_text(user_text, self._workspace_root)
            if fp:
                original, err = read_file_content(fp)
                if err:
                    return ActionResult(True, f"Could not read file: {err}", kind="file_edit")
                fname = Path(fp).name
                edit_prompt = (
                    f"The user wants to: {user_text}\n\n"
                    f"Here is the current content of {fname}:\n```\n{original[:6000]}\n```\n\n"
                    f"Provide the COMPLETE updated file content wrapped in a single "
                    f"```{Path(fp).suffix.lstrip('.')} ... ``` block. "
                    f"Make only the changes requested. Keep all other code identical.")
                proposed_raw = self._chat_local_stream(edit_prompt)
                proposed = extract_code_block(proposed_raw)
                diff = compute_diff(original, proposed, fname)
                if diff:
                    return ActionResult(False,
                        f"Here is the proposed change to **{fname}**. "
                        f"Review the diff and click Apply or Reject.",
                        kind="file_edit",
                        diff_lines=diff, file_path=fp,
                        proposed_content=proposed,
                        active_model=self.active_model)
                return ActionResult(True,
                    "No changes needed — the file already matches the request.",
                    kind="file_edit")

        # Open commands
        if self._looks_like_open(norm):
            result = self._handle_open(user_text, norm)
            if result.handled:
                return result

        # PowerShell PC queries
        if self._is_ps_intent(norm):
            ps_cmd = self._build_ps_command(norm)
            if ps_cmd:
                if not is_powershell_safe(ps_cmd):
                    if on_ps_confirm and not on_ps_confirm(ps_cmd):
                        return ActionResult(True, self.say("Command cancelled."), kind="ps")
                if self.on_ps_status:
                    self.on_ps_status(True)
                try:
                    ps_out = run_powershell(ps_cmd)
                finally:
                    if self.on_ps_status:
                        self.on_ps_status(False)
                write_debug(f"PS output: {ps_out[:200]}")
                augmented = f"{user_text}\n\n[PowerShell output]:\n{ps_out}"
                reply = self._chat_local_stream(augmented)
                return ActionResult(False, reply, kind="ps")

        # ── Phase 6: Index workspace manually ─────────────────────────────────
        if 'index my workspace' in norm or 'index workspace' in norm:
            if self.workspace_indexer:
                ws = self._workspace_root
                n = self.workspace_indexer.index_workspace(ws)
                return ActionResult(True, f"Workspace indexed: {n} files from {ws}.",
                                    kind="workspace")
            return ActionResult(True, "Workspace indexer not available.", kind="workspace")

        # Clipboard-assist shortcut phrases
        if matches_any(norm, ASSIST_KEYWORDS):
            clip = get_clipboard()
            if clip and len(clip) > 20:
                extra = self._build_context_injection(user_text, clipboard_text=clip)
                reply = self._chat_local_stream(user_text, extra_context=extra)
                return ActionResult(False, reply, kind="chat",
                                    active_model=self.active_model)

        # General LLM — inject workspace + memory + git context
        git_ctx  = get_git_context(self._workspace_root)
        extra    = self._build_context_injection(user_text, git_ctx=git_ctx)
        reply    = self._chat_local_stream(user_text, extra_context=extra)
        return ActionResult(False, reply, kind="chat", active_model=self.active_model)

    # ── Helper methods ────────────────────────────────────────────────────────

    def _time_reply(self):
        t = datetime.now().strftime("%I:%M %p")
        return self.say(f"It is {t}.", f"الساعة دلوقتي {t}.")

    def _date_reply(self):
        d = datetime.now()
        if self.use_arabic:
            days_ar   = ["الإثنين","الثلاثاء","الأربعاء","الخميس","الجمعة","السبت","الأحد"]
            months_ar = ["يناير","فبراير","مارس","أبريل","مايو","يونيو",
                         "يوليو","أغسطس","سبتمبر","أكتوبر","نوفمبر","ديسمبر"]
            return f"النهارده {days_ar[d.weekday()]} {d.day} {months_ar[d.month-1]} {d.year}."
        return d.strftime("Today is %A, %B %d, %Y.")

    def _extract_note_content(self, norm, trigger_words):
        for word in trigger_words:
            w = normalize_text(word)
            if w in norm:
                remainder = norm.split(w, 1)[1].strip()
                for filler in ["that", "this", "إن", "ان", "إنك", "انك"]:
                    if remainder.startswith(filler + " "):
                        remainder = remainder[len(filler):].strip()
                return remainder
        return ""

    def _looks_like_open(self, norm):
        if re.search(r"[a-z]:\\", norm):
            return True
        if any(norm.startswith(normalize_text(v)) for v in OPEN_VERBS):
            return True
        if "http://" in norm or "https://" in norm or "www." in norm:
            return True
        return any(a in norm for aliases in KNOWN_URLS.values() for a in aliases)

    def _handle_open(self, original, norm):
        m = re.search(r"([A-Za-z]:\\[^\n\r\"']+)", original)
        if m:
            p = Path(m.group(1).strip())
            if p.exists():
                os.startfile(str(p))
                return ActionResult(True, self.say(f"Opened {p.name}."), kind="open_path")

        um = re.search(
            r"((?:https?://|www\.)[^\s]+|[a-z0-9-]+\.(?:com|net|org|io|ai|dev|co|eg)(?:/[^\s]*)?)",
            norm)
        if um:
            url = ensure_url(um.group(1))
            webbrowser.open(url)
            return ActionResult(True, self.say(f"Opened {url}."), kind="open_url")

        target = self._strip_open_verbs(norm)
        if not target:
            return ActionResult(False, "", kind="none")

        for key, aliases in {
            "desktop":   ["desktop", "سطح المكتب", "الديسكتوب"],
            "documents": ["documents", "document", "docs", "المستندات"],
            "downloads": ["downloads", "download", "التنزيلات", "التحميلات"],
            "pictures":  ["pictures", "photos", "images", "الصور"],
            "videos":    ["videos", "video", "الفيديوهات"],
            "music":     ["music", "songs", "الموسيقى"],
        }.items():
            if any(normalize_text(a) in target for a in aliases):
                os.startfile(str(SPECIAL_FOLDERS[key]))
                return ActionResult(True, self.say(f"Opened {key}."), kind="open_folder")

        for key, aliases in KNOWN_URLS.items():
            if any(normalize_text(a) in target for a in aliases):
                webbrowser.open(URL_VALUES[key])
                return ActionResult(True, self.say("Opened website."), kind="open_url")

        for app in KNOWN_APPS:
            if any(normalize_text(a) in target for a in app["aliases"]):
                try:
                    self._launch_app(app)
                    return ActionResult(True, self.say(f"Opened {app['name']}."), kind="open_app")
                except Exception:
                    pass

        sm = self._search_start_menu(target)
        if sm:
            os.startfile(str(sm))
            return ActionResult(True, self.say(f"Opened {sm.stem}."), kind="open_shortcut")

        ff = self._search_files(target)
        if ff:
            os.startfile(str(ff))
            return ActionResult(True, self.say(f"Opened {ff.name}."), kind="open_file")

        return ActionResult(True, self.say(f"Couldn't find '{target}'."), kind="not_found")

    def _strip_open_verbs(self, norm):
        target = norm
        changed = True
        while changed:
            changed = False
            for w in OPEN_VERBS + OPEN_FILLERS:
                tok = normalize_text(w)
                if target.startswith(tok + " "):
                    target = target[len(tok):].strip()
                    changed = True
        return target.strip()

    def _launch_app(self, app):
        if "uri" in app:
            os.startfile(app["uri"])
            return
        for c in app.get("candidates", []):
            resolved = shutil.which(c) or c
            if Path(str(resolved)).exists() or shutil.which(c):
                if str(resolved).lower().endswith((".cmd", ".bat", ".lnk")):
                    os.startfile(str(resolved))
                else:
                    subprocess.Popen([str(resolved)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
        raise FileNotFoundError(app["name"])

    def _search_start_menu(self, target):
        best, best_score = None, 0.0
        for root in START_MENU_DIRS:
            if not root.exists():
                continue
            for p in root.rglob("*"):
                if p.suffix.lower() not in {".lnk", ".url"}:
                    continue
                score = self._score(target, normalize_text(p.stem))
                if score >= 0.99:
                    return p
                if score > best_score:
                    best_score, best = score, p
        return best if best_score >= 0.78 else None

    def _search_files(self, target):
        best, best_score = None, 0.0
        deadline = time.time() + 8
        for root_s in self.config.get("search_roots", []):
            root = Path(root_s)
            if not root.exists():
                continue
            for cur_root, dirnames, filenames in os.walk(root):
                if time.time() > deadline:
                    return best
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                cur = Path(cur_root)
                for name in list(dirnames) + list(filenames):
                    c = cur / name
                    cnorm = normalize_text(c.stem if c.is_file() else c.name)
                    score = self._score(target, cnorm)
                    if score >= 0.99:
                        return c
                    if score > best_score:
                        best_score, best = score, c
        return best if best_score >= 0.80 else None

    def _score(self, a, b):
        if not a or not b:
            return 0.0
        if a == b:
            return 1.0
        if a in b:
            return min(0.97, len(a) / max(len(b), 1) + 0.25)
        from difflib import SequenceMatcher
        return SequenceMatcher(None, a, b).ratio()


# ══════════════════════════════════════════════════════════════════════════════
# Phase 6 — Code Assistant Features
# ══════════════════════════════════════════════════════════════════════════════

# ── Phase 6 constants ─────────────────────────────────────────────────────────
WORKSPACE_EXTS = frozenset({'.py', '.js', '.ts', '.cs', '.cpp', '.h', '.json', '.md'})
WORKSPACE_SKIP_DIRS = frozenset({
    '.git', '.venv', '__pycache__', 'node_modules', 'AppData',
    'Windows', 'Program Files', 'Program Files (x86)', '.mypy_cache',
    'dist', 'build', '.tox', 'Lib', 'Scripts', 'Include',
})
_VENV_OSS_PYTHON = APP_DIR / '.venv_oss' / 'Scripts' / 'python.exe'
_VENV_LEGACY_PYTHON = APP_DIR / '.venv' / 'Scripts' / 'python.exe'
VENV_PYTHON_EXE  = str(_VENV_OSS_PYTHON if _VENV_OSS_PYTHON.exists() else _VENV_LEGACY_PYTHON)
TEMP_EXEC_PATH   = APP_DIR / 'temp_rami_exec.py'
CONTEXT_TOKEN_BUDGET = 10_000
EXEC_DANGER_IMPORTS  = ['os.system', 'shutil.rmtree', 'subprocess']
CODER_MODEL_KEYS     = ('coder', 'deepseek', 'codellama', 'qwen2.5-coder', 'starcoder')

FILE_READ_WORDS  = ['read ', 'show me ', 'display ', 'what is in ', '/read ']
FILE_EDIT_WORDS  = ['edit ', 'fix ', 'change ', 'update ', 'modify ', 'rewrite ', '/edit ']
CODE_RUN_WORDS   = ['run this', 'test this', 'execute this', 'does this work', '/run']
GIT_STATUS_WORDS = ['git status', 'what changed', 'what did i change', 'what branch',
                    'git log', 'git diff', 'uncommitted']
GIT_COMMIT_WORDS = ['commit my changes', 'write a commit message', 'commit this', 'make a commit']
GIT_UNDO_WORDS   = ['undo my last commit', 'revert last commit']
DIAGNOSE_WORDS   = ['diagnose', 'fix this error', 'debug this', 'what is this error',
                    'why am i getting', 'explain this error', 'analyze this error']
CODING_ROUTE_KEYS = [
    '.py', '.js', '.ts', '.cpp', '.cs', 'def ', 'class ', 'import ',
    'traceback', 'stack trace', 'error:', 'exception:', '/run', '/edit', '/read',
    'syntax error', 'attribute error', 'value error', 'type error',
]
VISION_ROUTE_KEYS = ['look at my screen', 'see my screen', 'what do you see',
                     'analyze my screen', "what's on my screen", 'describe my screen']
_FILE_PATH_RE = re.compile(
    r'\b((?:[A-Za-z]:[\\/])?[\w/\\.-]+\.(?:py|js|ts|cs|cpp|h|json|md))\b',
    re.IGNORECASE)
_CODE_BLOCK_RE = re.compile(r'```(?:\w+)?\n?(.*?)```', re.DOTALL)
_TB_PY_RE  = re.compile(r'File "([^"]+)", line (\d+)', re.IGNORECASE)
_TB_JS_RE  = re.compile(r'at .+?\(([^)]+):(\d+):\d+\)', re.IGNORECASE)
_PY_IMP_RE = re.compile(
    r'^(?:from\s+([\w\.]+)\s+import|import\s+([\w\.]+))', re.MULTILINE)
_JS_IMP_RE = re.compile(
    r"""(?:require|import)\s*\(?['"]([\.\/][^'"]+)['"]""", re.MULTILINE)


# ── Token helpers ─────────────────────────────────────────────────────────────
def estimate_tokens(text: str) -> int:
    """Fast estimate: ~4 chars per token."""
    return max(1, len(text) // 4)


def trim_context_to_budget(parts: list, budget: int = CONTEXT_TOKEN_BUDGET) -> str:
    """
    parts: list of (priority: int, text: str)
    priority 1 = drop first (clipboard), 4 = keep longest (git context).
    Returns joined string within token budget.
    """
    sorted_parts = sorted(parts, key=lambda x: x[0], reverse=True)
    kept, remaining = [], budget
    for pri, text in sorted_parts:
        t = estimate_tokens(text)
        if t <= remaining:
            kept.append((pri, text))
            remaining -= t
        elif remaining > 100:
            kept.append((pri, text[:remaining * 4] + '\n[...truncated for budget]'))
            remaining = 0
        # else skip this part entirely
    kept.sort(key=lambda x: x[0])  # re-order: lowest priority first (top of prompt)
    return '\n\n'.join(t for _, t in kept)


# ── Model routing ─────────────────────────────────────────────────────────────
def classify_message(text: str) -> str:
    """Return 'coding', 'vision', 'system_command', or 'general'."""
    low = text.lower()
    if any(low.startswith(p) for p in ('/ps ', '/run', '/edit ', '/read ')):
        return 'system_command' if low.startswith('/ps') else 'coding'
    if any(k in low for k in PS_DETECT_WORDS):
        return 'system_command'
    if detect_traceback(text):
        return 'coding'
    if any(k in low for k in VISION_ROUTE_KEYS):
        return 'vision'
    if any(k in low for k in CODING_ROUTE_KEYS):
        return 'coding'
    return 'general'


def select_model_for_type(message_type: str, installed: list, config: dict):
    """Return (model_name, type_label). model_name may be None for vision_unavailable."""
    if not installed:
        return config.get('ollama_model', ''), 'general'
    if message_type == 'vision':
        for m in installed:
            if any(k in m.lower() for k in ('llava', 'vision', 'bakllava')):
                return m, 'vision'
        return None, 'vision_unavailable'
    if message_type == 'coding':
        for m in installed:
            if any(k in m.lower() for k in CODER_MODEL_KEYS):
                return m, 'coder'
    return config.get('ollama_model', installed[0] if installed else ''), 'general'


# ── WorkspaceIndexer ──────────────────────────────────────────────────────────
class WorkspaceIndexer:
    """Indexes code files in the workspace into SQLite FTS5 for fast search."""

    def __init__(self, db_path, logger):
        self.logger          = logger
        self._db_path        = str(db_path)
        self._lock           = threading.Lock()
        self.file_count      = 0
        self.last_indexed    = None
        self._workspace_root = ''
        self._conn           = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute('PRAGMA journal_mode=WAL')
        self._fts_ok         = False
        self._init_fts()

    def _init_fts(self):
        try:
            with self._lock:
                self._conn.executescript(
                    'CREATE VIRTUAL TABLE IF NOT EXISTS code_index '
                    "USING fts5(path UNINDEXED, filename, content, tokenize='ascii');"
                )
                self._conn.commit()
                row = self._conn.execute('SELECT COUNT(*) FROM code_index').fetchone()
                self.file_count = row[0] if row else 0
            self._fts_ok = True
        except Exception as exc:
            self.logger.warning('FTS5 init failed (SQLite may lack FTS5): %s', exc)

    def index_workspace(self, root: str) -> int:
        if not self._fts_ok:
            return 0
        root_path = Path(root)
        if not root_path.exists():
            self.logger.warning('Workspace root not found: %s', root)
            return 0
        self._workspace_root = root
        entries = []
        deadline = time.time() + 120
        for cur, dirs, files in os.walk(root_path):
            if time.time() > deadline:
                break
            dirs[:] = [d for d in dirs if d not in WORKSPACE_SKIP_DIRS]
            cur_p = Path(cur)
            for fname in files:
                fp = cur_p / fname
                if fp.suffix.lower() not in WORKSPACE_EXTS:
                    continue
                try:
                    content = fp.read_text(encoding='utf-8', errors='replace')
                    if len(content) > 200_000:
                        continue
                    entries.append((str(fp), fname, content))
                except Exception:
                    pass
        try:
            with self._lock:
                self._conn.execute('DELETE FROM code_index')
                self._conn.executemany(
                    'INSERT INTO code_index (path, filename, content) VALUES (?,?,?)',
                    entries)
                self._conn.commit()
            self.file_count   = len(entries)
            self.last_indexed = datetime.now()
            self.logger.info('Workspace indexed: %d files from %s', len(entries), root)
        except Exception as exc:
            self.logger.warning('Workspace index write failed: %s', exc)
        return self.file_count

    def search(self, query: str, limit: int = 3) -> list:
        """Return list of (path, filename, excerpt) for top matches."""
        if not self._fts_ok or not query.strip():
            return []
        safe_q = re.sub(r'[^\w\s]', ' ', query).strip()
        words = [w for w in safe_q.split() if len(w) > 3][:6]
        if not words:
            return []
        fts_q = ' OR '.join(words)
        try:
            with self._lock:
                rows = self._conn.execute(
                    'SELECT path, filename, content FROM code_index '
                    'WHERE code_index MATCH ? LIMIT ?', (fts_q, limit)
                ).fetchall()
            return [(p, fn, self._excerpt(c, words)) for p, fn, c in rows]
        except Exception as exc:
            self.logger.debug('Workspace search error: %s', exc)
            return []

    def get_file_content(self, path: str):
        if not self._fts_ok:
            return None
        try:
            with self._lock:
                row = self._conn.execute(
                    'SELECT content FROM code_index WHERE path = ?', (path,)
                ).fetchone()
            return row[0] if row else None
        except Exception:
            return None

    @staticmethod
    def _excerpt(content: str, keywords: list, max_chars: int = 2000) -> str:
        lines = content.splitlines()
        best_i, best_score = 0, 0
        for i, ln in enumerate(lines):
            ll = ln.lower()
            score = sum(1 for k in keywords if k.lower() in ll)
            if score > best_score:
                best_score, best_i = score, i
        start = max(0, best_i - 10)
        end   = min(len(lines), best_i + 30)
        return '\n'.join(lines[start:end])[:max_chars]


# ── File operations ───────────────────────────────────────────────────────────
def read_file_content(path: str):
    """Return (content: str, error: str|None)."""
    try:
        p = Path(path)
        if not p.exists():
            return None, f'File not found: {path}'
        if p.stat().st_size > 500_000:
            return None, f'File too large (>500 KB): {p.name}'
        return p.read_text(encoding='utf-8', errors='replace'), None
    except Exception as exc:
        return None, str(exc)


def compute_diff(original_text: str, new_text: str, filename: str = 'file') -> list:
    """Return unified diff lines list."""
    from difflib import unified_diff
    orig = original_text.splitlines(keepends=True)
    new  = new_text.splitlines(keepends=True)
    return list(unified_diff(orig, new,
                             fromfile=f'a/{filename}',
                             tofile=f'b/{filename}',
                             lineterm=''))


def write_file_with_backup(path: str, new_content: str):
    """Write new_content to path with .rami_backup copy. Returns (ok: bool, detail: str)."""
    try:
        p = Path(path)
        backup = p.with_suffix(p.suffix + '.rami_backup')
        if p.exists():
            shutil.copy2(str(p), str(backup))
        p.write_text(new_content, encoding='utf-8')
        lines = len(new_content.splitlines())
        write_debug(f'FILE WRITE: {path} — {lines} lines. Backup: {backup.name}')
        return True, str(backup)
    except Exception as exc:
        write_debug(f'FILE WRITE FAILED: {path} — {exc}')
        return False, str(exc)


def extract_code_block(text: str) -> str:
    """Extract first ```...``` block from LLM response, or return raw text."""
    m = _CODE_BLOCK_RE.search(text)
    return m.group(1).strip() if m else text.strip()


def extract_file_path_from_text(text: str, workspace_root: str = '') -> str:
    """Find first valid file path referenced in user text. Returns path string or ''."""
    for m in _FILE_PATH_RE.finditer(text):
        raw = m.group(1)
        p = Path(raw)
        if p.exists():
            return str(p)
        if workspace_root:
            full = Path(workspace_root) / raw
            if full.exists():
                return str(full)
    return ''


# ── Code execution ────────────────────────────────────────────────────────────
def has_danger_imports(code: str) -> list:
    return [d for d in EXEC_DANGER_IMPORTS if d in code]


def run_python_code(code: str, timeout: int = 30):
    """Write code to temp file, run with venv Python, delete temp.
    Returns (stdout: str, stderr: str, exit_code: int)."""
    tmp = TEMP_EXEC_PATH
    try:
        tmp.write_text(code, encoding='utf-8')
        result = subprocess.run(
            [VENV_PYTHON_EXE, str(tmp)],
            capture_output=True, text=True, timeout=timeout,
            cwd=str(APP_DIR), encoding='utf-8', errors='replace',
        )
        stdout = (result.stdout or '')[:3000]
        stderr = (result.stderr or '')[:1000]
        write_debug(f'CODE EXEC exit={result.returncode}: {stdout[:80]}')
        return stdout, stderr, result.returncode
    except subprocess.TimeoutExpired:
        write_debug('CODE EXEC: timed out after 30s')
        return '', 'Execution timed out after 30 seconds.', -1
    except Exception as exc:
        return '', str(exc), -1
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


# ── Git ───────────────────────────────────────────────────────────────────────
def _run_git(args: list, cwd: str, timeout: int = 8) -> str:
    try:
        r = subprocess.run(['git'] + args, capture_output=True, text=True,
                           timeout=timeout, cwd=cwd,
                           encoding='utf-8', errors='replace')
        return r.stdout.strip() if r.returncode == 0 else ''
    except Exception:
        return ''


def get_git_status(workspace_root: str):
    """Return (branch: str, has_changes: bool, is_repo: bool)."""
    if not (Path(workspace_root) / '.git').exists():
        return '', False, False
    branch = _run_git(['branch', '--show-current'], workspace_root) or 'HEAD'
    status = _run_git(['status', '--porcelain'], workspace_root)
    return branch, bool(status.strip()), True


def get_git_context(workspace_root: str) -> str:
    """Return injected git context block, or '' if not a git repo."""
    if not (Path(workspace_root) / '.git').exists():
        return ''
    parts = []
    branch = _run_git(['branch', '--show-current'], workspace_root)
    if branch:
        parts.append(f'Branch: {branch}')
    status = _run_git(['status', '--short'], workspace_root)
    if status:
        parts.append(f'Status:\n{status[:400]}')
    diff_stat = _run_git(['diff', '--stat'], workspace_root)
    if diff_stat:
        parts.append(f'Diff stat:\n{diff_stat[:400]}')
    log = _run_git(['log', '--oneline', '-10'], workspace_root)
    if log:
        parts.append(f'Recent commits:\n{log}')
    return ('[Git context]\n' + '\n'.join(parts)) if parts else ''


def run_git_command_safe(cmd_args: list, workspace_root: str):
    """Run a pre-approved git command. Returns (stdout: str, error: str|None)."""
    try:
        r = subprocess.run(['git'] + cmd_args, capture_output=True, text=True,
                           timeout=15, cwd=workspace_root,
                           encoding='utf-8', errors='replace')
        write_debug(f"GIT: git {' '.join(cmd_args)} → exit {r.returncode}")
        if r.returncode == 0:
            return r.stdout.strip(), None
        return '', r.stderr.strip() or 'git command failed'
    except Exception as exc:
        return '', str(exc)


# ── Traceback detection ───────────────────────────────────────────────────────
def detect_traceback(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in [
        'traceback (most recent call last)', 'error:', 'exception:',
        'syntaxerror', 'nameerror', 'typeerror', 'valueerror',
        'attributeerror', 'importerror', 'at line ', 'unhandled exception',
        'uncaught referenceerror',
    ])


def parse_traceback(text: str) -> list:
    """Return list of (filepath, lineno) pairs (innermost last)."""
    found = []
    for m in _TB_PY_RE.finditer(text):
        found.append((m.group(1), int(m.group(2))))
    if not found:
        for m in _TB_JS_RE.finditer(text):
            found.append((m.group(1), int(m.group(2))))
    return found


def get_code_context_from_traceback(tb_text: str, ctx_lines: int = 10) -> str:
    refs = parse_traceback(tb_text)
    if not refs:
        return ''
    fp, ln = refs[-1]
    content, err = read_file_content(fp)
    if err:
        return f'[Could not read {fp}: {err}]'
    lines = content.splitlines()
    start = max(0, ln - ctx_lines - 1)
    end   = min(len(lines), ln + ctx_lines)
    snippet = '\n'.join(f'{start+i+1}: {l}' for i, l in enumerate(lines[start:end]))
    return f'[Code context — {Path(fp).name}, lines {start+1}–{end}]\n{snippet}'


# ── Multi-file context ────────────────────────────────────────────────────────
def detect_local_imports(content: str, file_path: str, workspace_root: str) -> list:
    base = Path(file_path).parent
    ws   = Path(workspace_root)
    found = []
    sfx = Path(file_path).suffix.lower()
    if sfx == '.py':
        for m in _PY_IMP_RE.finditer(content):
            mod = (m.group(1) or m.group(2) or '').replace('.', os.sep)
            for ext in ('.py', os.sep + '__init__.py'):
                c = (base / (mod + ext)).resolve()
                if c.exists() and str(c).startswith(str(ws)):
                    found.append(str(c))
    elif sfx in ('.js', '.ts'):
        for m in _JS_IMP_RE.finditer(content):
            rel = m.group(1)
            for ext in ('', '.js', '.ts', '/index.js', '/index.ts'):
                c = (base / (rel + ext)).resolve()
                if c.exists():
                    found.append(str(c))
    return list(dict.fromkeys(found))


def assemble_file_context(file_path: str, workspace_root: str,
                           max_tokens: int = 8000):
    """Return (context_str, [filenames_included]) for file + its local imports."""
    parts, names, budget = [], [], max_tokens
    content, err = read_file_content(file_path)
    if err:
        return f'[Cannot read {file_path}: {err}]', []
    fname = Path(file_path).name
    toks  = estimate_tokens(content)
    if toks <= budget:
        parts.append(f'[File: {fname}]\n{content}')
        names.append(fname)
        budget -= toks
    else:
        parts.append(f'[File: {fname} (truncated)]\n{content[:budget * 4]}')
        names.append(fname)
        budget = 0
    for imp in detect_local_imports(content, file_path, workspace_root)[:5]:
        if budget <= 100:
            break
        ic, ie = read_file_content(imp)
        if ie or not ic:
            continue
        iname = Path(imp).name
        it = estimate_tokens(ic)
        if it <= budget:
            parts.append(f'[Import: {iname}]\n{ic}')
            names.append(iname)
            budget -= it
        else:
            parts.append(f'[Import: {iname} (truncated)]\n{ic[:budget * 4]}')
            names.append(iname)
            budget = 0
    return '\n\n'.join(parts), names
