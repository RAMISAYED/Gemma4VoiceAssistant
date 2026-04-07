import asyncio
import ctypes
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import edge_tts
import pygame
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw
from pystray import MenuItem as item
from vosk import KaldiRecognizer, Model, SetLogLevel

try:
    from pykinect2 import PyKinectRuntime, PyKinectV2
    PYKINECT_AVAILABLE = True
except Exception:
    PyKinectRuntime = None
    PyKinectV2 = None
    PYKINECT_AVAILABLE = False


SetLogLevel(-1)

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "assistant_config.json"
LOG_PATH = APP_DIR / "assistant.log"
MODELS_DIR = APP_DIR / "models"
OLLAMA_API = "http://127.0.0.1:11434/api/chat"
OLLAMA_EXE = Path(r"C:\Users\Rami\Apps\Ollama\ollama.exe")
MUTEX_NAME = "Local\\Gemma4NativeTrayAssistant"
USER_HOME = Path.home()
START_MENU_DIRS = [
    USER_HOME / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs"),
]
SPECIAL_FOLDERS = {
    "desktop": USER_HOME / "Desktop",
    "documents": USER_HOME / "Documents",
    "downloads": USER_HOME / "Downloads",
    "pictures": USER_HOME / "Pictures",
    "videos": USER_HOME / "Videos",
    "music": USER_HOME / "Music",
    "home": USER_HOME,
}
VOICE_SAMPLES = {
    "ar-EG-SalmaNeural": "اهلا، انا جيما. جاهزة اساعدك على الكمبيوتر.",
    "ar-EG-ShakirNeural": "اهلا، انا جيما. جاهز اساعدك على الكمبيوتر.",
    "en-US-AriaNeural": "Hello, I am Zaki. I am ready to help on your PC.",
    "en-US-JennyNeural": "Hello, I am Zaki. I am ready to help on your PC.",
}
KNOWN_URLS = {
    "youtube": ["youtube", "يوتيوب"],
    "gmail": ["gmail", "email", "mail", "جي ميل", "جيميل", "الايميل"],
    "google": ["google", "جوجل"],
    "facebook": ["facebook", "فيسبوك"],
    "instagram": ["instagram", "انستجرام"],
    "x": ["twitter", "x", "تويتر"],
    "whatsapp": ["whatsapp", "واتساب", "واتس"],
    "chatgpt": ["chatgpt", "شات جي بي تي", "chat gpt"],
    "github": ["github", "جيتهاب", "git hub"],
}
URL_VALUES = {
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "facebook": "https://www.facebook.com",
    "instagram": "https://www.instagram.com",
    "x": "https://x.com",
    "whatsapp": "https://web.whatsapp.com",
    "chatgpt": "https://chatgpt.com",
    "github": "https://github.com",
}
KNOWN_APPS = [
    {
        "name": "Notepad",
        "aliases": ["notepad", "notes", "memo", "المفكره", "المفكرة", "نوت باد"],
        "candidates": ["notepad.exe"],
    },
    {
        "name": "Calculator",
        "aliases": ["calculator", "calc", "اله حاسبه", "الاله الحاسبه", "الحاسبه"],
        "candidates": ["calc.exe"],
    },
    {
        "name": "File Explorer",
        "aliases": ["file explorer", "explorer", "files", "الملفات", "فايل اكسبلورر"],
        "candidates": ["explorer.exe"],
    },
    {
        "name": "Settings",
        "aliases": ["settings", "windows settings", "الاعدادات", "اعدادات"],
        "uri": "ms-settings:",
    },
    {
        "name": "Task Manager",
        "aliases": ["task manager", "tasks", "مدير المهام", "التاسك مانجر"],
        "candidates": ["taskmgr.exe"],
    },
    {
        "name": "PowerShell",
        "aliases": ["powershell", "power shell", "باور شيل"],
        "candidates": ["powershell.exe"],
    },
    {
        "name": "Command Prompt",
        "aliases": ["cmd", "command prompt", "terminal", "ترمينال", "سي ام دي", "كوماند"],
        "candidates": ["cmd.exe", "wt.exe"],
    },
    {
        "name": "Microsoft Edge",
        "aliases": ["edge", "browser", "internet", "متصفح", "ايدج"],
        "candidates": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
    },
    {
        "name": "Google Chrome",
        "aliases": ["chrome", "google chrome", "كروم"],
        "candidates": [r"C:\Program Files\Google\Chrome\Application\chrome.exe"],
    },
    {
        "name": "Visual Studio Code",
        "aliases": ["vscode", "visual studio code", "code", "في اس كود", "فيسكود"],
        "candidates": ["code.cmd", r"C:\Users\Rami\AppData\Local\Programs\Microsoft VS Code\Code.exe"],
    },
]
OPEN_VERBS = [
    "open",
    "launch",
    "start",
    "run",
    "show",
    "browse",
    "go to",
    "افتح",
    "افتحي",
    "شغل",
    "شغلي",
    "وريني",
    "ورينى",
    "ادخل",
    "روح",
    "روحني",
    "روحلى",
]
OPEN_FILLERS = [
    "please",
    "the",
    "my",
    "a",
    "an",
    "for me",
    "folder",
    "file",
    "website",
    "app",
    "program",
    "لو سمحت",
    "من فضلك",
    "لي",
    "لى",
    "ليا",
    "المجلد",
    "الملف",
    "البرنامج",
    "التطبيق",
    "الموقع",
]
PAUSE_LISTENING_WORDS = [
    "stop listening",
    "pause listening",
    "sleep now",
    "نامي",
    "وقفي سماع",
    "اسكتي",
]
TIME_WORDS = ["what time", "time is it", "الساعة كام", "الوقت كام", "الساعه كام"]
DATE_WORDS = ["what date", "what day", "التاريخ ايه", "النهارده كام", "ايه التاريخ"]
SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    "AppData",
    "Windows",
    "Program Files",
    "Program Files (x86)",
}
REMOVED_CONFIG_KEYS = {
    "cloud_enabled",
    "cloud_provider",
    "cloud_model",
    "cloud_reasoning_effort",
    "cloud_timeout_seconds",
    "cloud_api_key",
}


def acquire_single_instance():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:
        return None
    return mutex


def build_default_config():
    return {
        "assistant_name": "Zaki",
        "language": "ar-EG",
        "voice": "ar-EG-SalmaNeural",
        "wake_phrases": ["zaki", "زاكي", "زكي", "يا زكي", "يا زاكي"],
        "ollama_model": "gemma4:e4b",
        "speak_replies": True,
        "listen_on_startup": False,
        "room_presence_enabled": True,
        "room_presence_grace_seconds": 8,
        "listen_timeout_seconds": 10,
        "context_turns": 6,
        "input_device_name": "",
        "search_roots": [
            str(SPECIAL_FOLDERS["desktop"]),
            str(SPECIAL_FOLDERS["documents"]),
            str(SPECIAL_FOLDERS["downloads"]),
        ],
    }


def deep_merge(defaults, current):
    merged = dict(defaults)
    merged.update(current or {})
    return merged


def sanitize_config(config):
    cleaned = dict(config or {})
    for key in REMOVED_CONFIG_KEYS:
        cleaned.pop(key, None)
    return cleaned


def load_config():
    defaults = build_default_config()
    if CONFIG_PATH.exists():
        try:
            current = sanitize_config(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            current = {}
    else:
        current = {}

    config = sanitize_config(deep_merge(defaults, current))
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config


def save_config(config):
    cleaned = sanitize_config(config)
    CONFIG_PATH.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return cleaned


def setup_logging():
    logger = logging.getLogger("gemma_tray")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def normalize_text(text):
    replacements = str.maketrans(
        {
            "أ": "ا",
            "إ": "ا",
            "آ": "ا",
            "ى": "ي",
            "ؤ": "و",
            "ئ": "ي",
            "ة": "ه",
            "_": " ",
        }
    )
    text = (text or "").lower().translate(replacements)
    text = re.sub(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]", "", text)
    text = re.sub(r"[^\w\s:/\\.-]", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def ensure_url(url_text):
    if url_text.startswith(("http://", "https://")):
        return url_text
    return f"https://{url_text}"


def matches_any(text, phrases):
    normalized = normalize_text(text)
    return any(normalize_text(phrase) in normalized for phrase in phrases)


def format_time_response(use_arabic):
    now = datetime.now()
    if use_arabic:
        return f"الساعة دلوقتي {now.strftime('%I:%M %p')}."
    return f"It is {now.strftime('%I:%M %p')}."


def format_date_response(use_arabic):
    now = datetime.now()
    if use_arabic:
        return now.strftime("النهارده %A %d %B %Y.")
    return now.strftime("Today is %A, %B %d, %Y.")


@dataclass
class ActionResult:
    handled: bool
    reply: str
    kind: str = "chat"


class SpeechOutput:
    def __init__(self, logger):
        self.logger = logger
        self.enabled = True
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._mixer_ready = False
        try:
            pygame.mixer.init()
            self._mixer_ready = True
        except Exception as exc:
            self.logger.exception("Could not initialize audio output: %s", exc)

    async def _save_tts(self, text, voice, output_path):
        communicator = edge_tts.Communicate(text=text, voice=voice)
        await communicator.save(str(output_path))

    def stop(self):
        self._stop_event.set()
        if self._mixer_ready:
            pygame.mixer.music.stop()

    def speak(self, text, voice):
        if not self.enabled or not text or not self._mixer_ready:
            return

        with self._lock:
            self._stop_event.clear()
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as handle:
                temp_path = Path(handle.name)

            try:
                asyncio.run(self._save_tts(text=text, voice=voice, output_path=temp_path))
                pygame.mixer.music.load(str(temp_path))
                pygame.mixer.music.play()

                while pygame.mixer.music.get_busy():
                    if self._stop_event.wait(0.1):
                        pygame.mixer.music.stop()
                        break
            except Exception as exc:
                self.logger.exception("TTS playback failed: %s", exc)
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass


class DesktopCommandRouter:
    def __init__(self, config, logger):
        self.config = config
        self.logger = logger
        self.history = []
        self.cloud_response_id = None

    @property
    def use_arabic(self):
        return str(self.config.get("language", "")).startswith("ar")

    def say(self, english, arabic):
        return arabic if self.use_arabic else english

    def system_prompt(self):
        assistant_name = self.config.get("assistant_name", "Zaki")
        if self.use_arabic:
            return (
                f"انت {assistant_name}، مساعدة مكتبية على ويندوز. اتكلمي بالمصري بشكل عملي وواضح ومختصر. "
                "لو المستخدم طلب شرح او كتابة او مساعدة عامة، جاوبي مباشرة."
            )
        return (
            f"You are {assistant_name}, a practical Windows desktop assistant. "
            "Be concise, helpful, and proactive."
        )

    def update_config(self, config):
        previous_signature = self._cloud_signature()
        self.config = config
        if self._cloud_signature() != previous_signature:
            self.cloud_response_id = None

    def _cloud_signature(self):
        return (
            bool(self.config.get("cloud_enabled", True)),
            str(self.config.get("cloud_provider", "openai")).strip().lower(),
            str(self.config.get("cloud_model", "gpt-5.4")).strip(),
            str(self._openai_api_key() or "").strip(),
        )

    def _max_history_messages(self):
        return max(2, int(self.config.get("context_turns", 6)) * 2)

    def _append_history(self, user_text, reply):
        if not reply:
            return
        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": reply})
        max_messages = self._max_history_messages()
        if len(self.history) > max_messages:
            self.history = self.history[-max_messages:]

    def _openai_api_key(self):
        env_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if env_key:
            return env_key
        return str(self.config.get("cloud_api_key", "") or "").strip()

    def cloud_enabled(self):
        return False

    def cloud_ready(self):
        return self.cloud_enabled() and bool(self._openai_api_key())

    def cloud_status(self):
        return "Local only"

    def cloud_diagnostics(self):
        return {
            "enabled": False,
            "provider": "removed",
            "model": "local-only",
            "reasoning_effort": "n/a",
            "has_api_key": False,
            "active_response_id": bool(self.cloud_response_id),
        }

    def ensure_ollama_running(self):
        try:
            urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2).read()
            return True
        except Exception:
            pass

        if OLLAMA_EXE.exists():
            subprocess.Popen([str(OLLAMA_EXE), "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(2)

        try:
            urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=4).read()
            return True
        except Exception:
            self.logger.exception("Could not reach Ollama after trying to start it.")
            return False

    def _chat_local(self, user_text):
        if not self.ensure_ollama_running():
            return self.say("I could not reach the local model.", "مش قادر اوصل للموديل المحلي دلوقتي.")

        messages = [{"role": "system", "content": self.system_prompt()}]
        max_messages = self._max_history_messages()
        messages.extend(self.history[-max_messages:])
        messages.append({"role": "user", "content": user_text})
        payload = {
            "model": self.config.get("ollama_model", "gemma4:e4b"),
            "messages": messages,
            "stream": False,
        }

        request = urllib.request.Request(
            OLLAMA_API,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=240) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            self.logger.error("Ollama HTTP error: %s", detail)
            return self.say("The local model returned an error.", "الموديل المحلي رجع خطا.")
        except Exception as exc:
            self.logger.exception("Ollama request failed: %s", exc)
            return self.say("I could not get a response from the local model.", "معرفتش اخد رد من الموديل المحلي.")

        reply = raw.get("message", {}).get("content", "").strip()
        if reply:
            self.cloud_response_id = None
            self._append_history(user_text, reply)
        return reply or self.say("I did not get a reply.", "مفيش رد واضح وصلني.")

    def _build_cloud_input(self, user_text):
        if self.cloud_response_id or not self.history:
            return user_text

        assistant_name = self.config.get("assistant_name", "Zaki")
        transcript = ["Conversation so far:"]
        for item in self.history[-self._max_history_messages() :]:
            speaker = "User" if item.get("role") == "user" else assistant_name
            transcript.append(f"{speaker}: {item.get('content', '')}")
        transcript.append(f"User: {user_text}")
        return "\n".join(transcript)

    def _extract_openai_reply(self, raw):
        direct_text = raw.get("output_text")
        if isinstance(direct_text, str) and direct_text.strip():
            return direct_text.strip()

        if isinstance(direct_text, list):
            merged = "".join(part for part in direct_text if isinstance(part, str)).strip()
            if merged:
                return merged

        chunks = []
        for item in raw.get("output", []):
            if item.get("type") != "message":
                continue
            for content in item.get("content", []):
                if content.get("type") != "output_text":
                    continue
                text = str(content.get("text", "")).strip()
                if text:
                    chunks.append(text)
        return "\n".join(chunks).strip()

    def _chat_openai(self, user_text):
        api_key = self._openai_api_key()
        if not api_key:
            return None

        payload = {
            "model": self.config.get("cloud_model", "gpt-5.4"),
            "instructions": self.system_prompt(),
            "input": self._build_cloud_input(user_text),
            "store": True,
        }
        reasoning_effort = str(self.config.get("cloud_reasoning_effort", "medium")).strip()
        if reasoning_effort:
            payload["reasoning"] = {"effort": reasoning_effort}
        if self.cloud_response_id:
            payload["previous_response_id"] = self.cloud_response_id

        request = urllib.request.Request(
            OPENAI_RESPONSES_API,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        timeout_seconds = max(30, int(self.config.get("cloud_timeout_seconds", 120)))

        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            self.logger.error("OpenAI HTTP error: %s", detail)
            if exc.code in {400, 401, 403, 404}:
                self.cloud_response_id = None
            return None
        except Exception as exc:
            self.logger.exception("OpenAI request failed: %s", exc)
            return None

        reply = self._extract_openai_reply(raw)
        if reply:
            response_id = str(raw.get("id", "")).strip()
            if response_id:
                self.cloud_response_id = response_id
            self._append_history(user_text, reply)
            return reply
        return None

    def chat(self, user_text):
        return self._chat_local(user_text)

    def route(self, user_text, dry_run=False):
        normalized = normalize_text(user_text)
        if not normalized:
            return ActionResult(True, self.say("I did not catch that.", "ماسمعتش الطلب بوضوح."))

        if matches_any(normalized, TIME_WORDS):
            return ActionResult(True, format_time_response(self.use_arabic), kind="time")

        if matches_any(normalized, DATE_WORDS):
            return ActionResult(True, format_date_response(self.use_arabic), kind="date")

        if matches_any(normalized, PAUSE_LISTENING_WORDS):
            return ActionResult(True, self.say("Pausing listening.", "هوقف السماع دلوقتي."), kind="pause")

        if self._looks_like_open_command(normalized):
            open_result = self._handle_open_command(user_text, normalized, dry_run=dry_run)
            if open_result.handled:
                return open_result

        return ActionResult(False, self.chat(user_text), kind="chat")

    def _looks_like_open_command(self, normalized):
        if re.search(r"[a-z]:\\", normalized):
            return True
        if any(normalized.startswith(normalize_text(verb)) for verb in OPEN_VERBS):
            return True
        if "http://" in normalized or "https://" in normalized or "www." in normalized:
            return True
        return any(alias in normalized for alias_list in KNOWN_URLS.values() for alias in alias_list)

    def _handle_open_command(self, original_text, normalized_text, dry_run=False):
        explicit_path = self._extract_existing_path(original_text)
        if explicit_path:
            if not dry_run:
                os.startfile(str(explicit_path))
            return ActionResult(True, self.say(f"I opened {explicit_path.name}.", f"فتحت لك {explicit_path.name}."), kind="open_path")

        direct_url = self._extract_url(normalized_text)
        if direct_url:
            if not dry_run:
                webbrowser.open(direct_url)
            return ActionResult(True, self.say(f"I opened {direct_url}.", f"فتحت لك {direct_url}."), kind="open_url")

        target_text = self._extract_target_text(normalized_text)
        if not target_text:
            return ActionResult(True, self.say("Tell me what you want me to open.", "قول لي افتح لك ايه."), kind="clarify")

        folder_path, folder_name = self._match_special_folder(target_text)
        if folder_path:
            if not dry_run:
                os.startfile(str(folder_path))
            return ActionResult(True, self.say(f"I opened your {folder_name}.", f"فتحت لك {folder_name}."), kind="open_folder")

        website_url = self._match_known_website(target_text)
        if website_url:
            if not dry_run:
                webbrowser.open(website_url)
            return ActionResult(True, self.say("I opened that website.", "فتحت لك الموقع."), kind="open_url")

        app_match = self._match_known_app(target_text)
        if app_match:
            if not dry_run:
                self._launch_app(app_match)
            return ActionResult(True, self.say(f"I opened {app_match['name']}.", f"فتحت لك {app_match['name']}."), kind="open_app")

        start_menu_match = self._search_start_menu(target_text)
        if start_menu_match:
            if not dry_run:
                os.startfile(str(start_menu_match))
            return ActionResult(True, self.say(f"I opened {start_menu_match.stem}.", f"فتحت لك {start_menu_match.stem}."), kind="open_shortcut")

        file_match = self._search_user_files(target_text)
        if file_match:
            if not dry_run:
                os.startfile(str(file_match))
            return ActionResult(True, self.say(f"I opened {file_match.name}.", f"فتحت لك {file_match.name}."), kind="open_file")

        return ActionResult(True, self.say(f"I could not find {target_text}.", f"مش لاقي {target_text}."), kind="not_found")

    def _extract_existing_path(self, original_text):
        path_match = re.search(r"([A-Za-z]:\\[^\n\r\"']+)", original_text)
        if not path_match:
            return None
        candidate = Path(path_match.group(1).strip())
        return candidate if candidate.exists() else None

    def _extract_url(self, normalized_text):
        match = re.search(
            r"((?:https?://|www\.)[^\s]+|[a-z0-9-]+\.(?:com|net|org|io|ai|dev|co|eg)(?:/[^\s]*)?)",
            normalized_text,
        )
        if not match:
            return None
        return ensure_url(match.group(1))

    def _extract_target_text(self, normalized_text):
        target = normalized_text
        changed = True
        while changed:
            changed = False
            for verb in OPEN_VERBS:
                token = normalize_text(verb)
                if target.startswith(token + " "):
                    target = target[len(token) :].strip()
                    changed = True
            for filler in OPEN_FILLERS:
                token = normalize_text(filler)
                if target.startswith(token + " "):
                    target = target[len(token) :].strip()
                    changed = True
        return target.strip()

    def _match_special_folder(self, target_text):
        folder_aliases = {
            "desktop": ["desktop", "سطح المكتب", "الديسكتوب"],
            "documents": ["documents", "document", "docs", "المستندات", "الدوكيومنتس"],
            "downloads": ["downloads", "download", "التنزيلات", "التحميلات", "الداونلودز"],
            "pictures": ["pictures", "photos", "images", "الصور"],
            "videos": ["videos", "video", "الفيديوهات", "الفيديو"],
            "music": ["music", "songs", "الموسيقي", "الموسيقى"],
            "home": ["home", "my files", "ملفاتي", "البيت"],
        }
        for key, aliases in folder_aliases.items():
            if any(normalize_text(alias) in target_text for alias in aliases):
                return SPECIAL_FOLDERS[key], key
        return None, None

    def _match_known_website(self, target_text):
        for key, aliases in KNOWN_URLS.items():
            if any(normalize_text(alias) in target_text for alias in aliases):
                return URL_VALUES[key]
        return None

    def _match_known_app(self, target_text):
        for app in KNOWN_APPS:
            if any(normalize_text(alias) in target_text for alias in app["aliases"]):
                return app
        return None

    def _launch_app(self, app):
        if "uri" in app:
            os.startfile(app["uri"])
            return

        for candidate in app.get("candidates", []):
            resolved = shutil.which(candidate) or candidate
            if Path(str(resolved)).exists() or shutil.which(candidate):
                if str(resolved).lower().endswith((".cmd", ".bat", ".lnk")):
                    os.startfile(str(resolved))
                else:
                    subprocess.Popen([str(resolved)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return

        raise FileNotFoundError(app["name"])

    def _search_start_menu(self, target_text):
        target_norm = normalize_text(target_text)
        best_path = None
        best_score = 0.0

        for root in START_MENU_DIRS:
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if path.suffix.lower() not in {".lnk", ".url"}:
                    continue
                score = self._score_match(target_norm, normalize_text(path.stem))
                if score > best_score:
                    best_score = score
                    best_path = path
                if score >= 0.99:
                    return path

        return best_path if best_score >= 0.78 else None

    def _search_user_files(self, target_text):
        target_norm = normalize_text(target_text)
        best_path = None
        best_score = 0.0
        deadline = time.time() + 8

        for root_text in self.config.get("search_roots", []):
            root = Path(root_text)
            if not root.exists():
                continue
            for current_root, dirnames, filenames in os.walk(root):
                if time.time() > deadline:
                    return best_path

                dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES]
                current_path = Path(current_root)

                for name in list(dirnames) + list(filenames):
                    candidate = current_path / name
                    candidate_norm = normalize_text(candidate.stem if candidate.is_file() else candidate.name)
                    score = self._score_match(target_norm, candidate_norm)
                    if score > best_score:
                        best_score = score
                        best_path = candidate
                    if score >= 0.99:
                        return candidate

        return best_path if best_score >= 0.80 else None

    def _score_match(self, target_norm, candidate_norm):
        if not target_norm or not candidate_norm:
            return 0.0
        if target_norm == candidate_norm:
            return 1.0
        if target_norm in candidate_norm:
            return min(0.97, len(target_norm) / max(len(candidate_norm), 1) + 0.25)
        from difflib import SequenceMatcher

        return SequenceMatcher(None, target_norm, candidate_norm).ratio()


class GemmaTrayAssistant:
    def __init__(self):
        self.config = load_config()
        self.logger = setup_logging()
        self.logger.info("Starting tray assistant")
        self.speaker = SpeechOutput(self.logger)
        self.router = DesktopCommandRouter(self.config, self.logger)
        self.audio_queue = queue.Queue()
        self.shutdown_event = threading.Event()
        self.listener_enabled = bool(self.config.get("listen_on_startup", True))
        self.busy = False
        self.awaiting_command = False
        self.status_text = "Starting up..."
        self.icon = None
        self.listener_thread = None
        self.worker_thread = None
        self.force_next_command = False
        self.reset_requested = True
        self.model_cache = {}
        self.current_language = self.config.get("language", "ar-EG")
        self.last_heard_text = ""
        self.awaiting_since = None
        self.room_presence_available = False
        self.room_presence_active = False
        self.room_presence_thread = None
        self.kinect_runtime = None
        self.last_presence_seen = 0.0

    def run(self):
        self.icon = pystray.Icon(
            "gemma_tray_assistant",
            self._build_icon_image(),
            "Gemma Assistant",
            menu=self._build_menu(),
        )
        self.icon.run(self._on_icon_ready)

    def _on_icon_ready(self, icon):
        self._ensure_ollama_in_background()
        self._start_listener_thread()
        self._start_room_presence_thread()
        self._refresh_idle_status()
        self.notify(
            "Gemma Assistant",
            "Tray assistant is running." if not self.router.use_arabic else "مساعد جيما شغال في الخلفية.",
        )

    def _build_icon_image(self):
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((6, 6, 58, 58), radius=16, fill=(180, 85, 52, 255))
        draw.ellipse((18, 16, 46, 44), fill=(255, 247, 237, 255))
        draw.rectangle((22, 38, 42, 48), fill=(255, 247, 237, 255))
        return image

    def _build_menu(self):
        return pystray.Menu(
            item(lambda _: f"Status: {self.status_text}", None, enabled=False),
            item(lambda _: "Pause Listening" if self.listener_enabled else "Resume Listening", self.toggle_listening),
            item(lambda _: f"Room Sensor: {self._room_menu_status()}", None, enabled=False),
            item("Listen For Next Command", self.listen_for_next_command),
            item("Test Voice", self.test_voice),
            item("Open Config", self.open_config),
            item("Reload Config", self.reload_config),
            item("Open Assistant Folder", self.open_folder),
            item("Quit", self.quit_app),
        )

    def set_status(self, text):
        self.status_text = text
        self.logger.info(text)
        if self.icon:
            self.icon.update_menu()

    def notify(self, title, message):
        try:
            if self.icon:
                self.icon.notify(message, title)
        except Exception:
            pass

    def _ensure_ollama_in_background(self):
        threading.Thread(target=self.router.ensure_ollama_running, daemon=True).start()

    def _room_menu_status(self):
        if not self.config.get("room_presence_enabled", True):
            return "Disabled"
        if not PYKINECT_AVAILABLE:
            return "Unavailable"
        if not self.room_presence_available:
            return "Starting"
        return "Detected" if self.room_presence_active else "Empty"

    def _room_gate_allows_listening(self):
        if not self.config.get("room_presence_enabled", True):
            return True
        if not PYKINECT_AVAILABLE or not self.room_presence_available:
            return True
        return self.room_presence_active

    def _should_accept_audio(self):
        if self.shutdown_event.is_set() or self.busy:
            return False
        if self.force_next_command or self.awaiting_command:
            return True
        if not self.listener_enabled:
            return False
        return self._room_gate_allows_listening()

    def _refresh_idle_status(self):
        if self.busy:
            return
        if self.awaiting_command:
            self.set_status("Wake phrase detected. Listening...")
            return
        if self.force_next_command:
            self.set_status("Listening for next command...")
            return
        if not self.listener_enabled:
            self.set_status("Paused")
            return
        if self.config.get("room_presence_enabled", True) and PYKINECT_AVAILABLE and self.room_presence_available:
            self.set_status("Room detected. Waiting for wake phrase..." if self.room_presence_active else "Room empty. Sleeping...")
            return
        self.set_status("Waiting for wake phrase...")

    def _start_listener_thread(self):
        if self.listener_thread and self.listener_thread.is_alive():
            return
        self.listener_thread = threading.Thread(target=self._listener_loop, daemon=True)
        self.listener_thread.start()

    def _start_room_presence_thread(self):
        if not self.config.get("room_presence_enabled", True):
            return
        if not PYKINECT_AVAILABLE:
            self.logger.warning("Kinect room presence support is unavailable.")
            return
        if self.room_presence_thread and self.room_presence_thread.is_alive():
            return
        self.room_presence_thread = threading.Thread(target=self._room_presence_loop, daemon=True)
        self.room_presence_thread.start()

    def _room_presence_loop(self):
        try:
            self.kinect_runtime = PyKinectRuntime.PyKinectRuntime(PyKinectV2.FrameSourceTypes_Body)
            self.room_presence_available = True
            self.logger.info("Kinect room presence monitor started.")
            self._refresh_idle_status()

            while not self.shutdown_event.is_set():
                tracked_now = False
                if self.kinect_runtime.has_new_body_frame():
                    body_frame = self.kinect_runtime.get_last_body_frame()
                    if body_frame is not None and getattr(body_frame, "bodies", None) is not None:
                        tracked_now = any(bool(getattr(body, "is_tracked", False)) for body in body_frame.bodies if body is not None)

                if tracked_now:
                    self.last_presence_seen = time.time()

                grace = max(3, int(self.config.get("room_presence_grace_seconds", 8)))
                active = self.last_presence_seen > 0 and (time.time() - self.last_presence_seen) <= grace

                if active != self.room_presence_active:
                    self.room_presence_active = active
                    if not active:
                        self.awaiting_command = False
                        self.awaiting_since = None
                        self.force_next_command = False
                        self._clear_audio_queue()
                    self.logger.info("Room presence changed: %s", "present" if active else "empty")
                    self._refresh_idle_status()

                time.sleep(0.15 if self.room_presence_active else 0.35)
        except Exception as exc:
            self.room_presence_available = False
            self.logger.exception("Kinect room presence monitor failed: %s", exc)
            self.notify("Gemma Assistant", "Kinect room sensor is unavailable. Falling back to normal listening.")
            self._refresh_idle_status()
        finally:
            if self.kinect_runtime is not None:
                try:
                    self.kinect_runtime.close()
                except Exception:
                    pass
                self.kinect_runtime = None

    def _load_model(self, language):
        model_path = MODELS_DIR / ("vosk-model-ar-mgb2-0.4" if str(language).startswith("ar") else "vosk-model-small-en-us-0.15")
        if language not in self.model_cache:
            self.logger.info("Loading speech model from %s", model_path)
            self.model_cache[language] = Model(str(model_path))
        return self.model_cache[language]

    def _audio_callback(self, indata, frames, time_info, status):
        if status:
            self.logger.warning("Audio callback status: %s", status)
        if not self._should_accept_audio():
            return
        self.audio_queue.put(bytes(indata))

    def _clear_audio_queue(self):
        while True:
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                return

    def _listener_loop(self):
        try:
            model = self._load_model(self.current_language)
            recognizer = KaldiRecognizer(model, 16000)
            recognizer.SetWords(False)

            with sd.RawInputStream(
                samplerate=16000,
                blocksize=8000,
                dtype="int16",
                channels=1,
                callback=self._audio_callback,
            ):
                while not self.shutdown_event.is_set():
                    if self.awaiting_command and self.awaiting_since:
                        timeout_seconds = max(3, int(self.config.get("listen_timeout_seconds", 10)))
                        if (time.time() - self.awaiting_since) > timeout_seconds:
                            self.awaiting_command = False
                            self.awaiting_since = None
                            self._refresh_idle_status()

                    if self.reset_requested:
                        self._clear_audio_queue()
                        model = self._load_model(self.current_language)
                        recognizer = KaldiRecognizer(model, 16000)
                        recognizer.SetWords(False)
                        self.reset_requested = False

                    try:
                        data = self.audio_queue.get(timeout=0.2)
                    except queue.Empty:
                        continue

                    if recognizer.AcceptWaveform(data):
                        result = json.loads(recognizer.Result())
                        final_text = result.get("text", "").strip()
                        if final_text:
                            self._handle_final_text(final_text)
                    else:
                        partial = json.loads(recognizer.PartialResult()).get("partial", "").strip()
                        if partial:
                            self.last_heard_text = partial
        except Exception as exc:
            self.logger.exception("Listener loop crashed: %s", exc)
            self.set_status("Microphone error")
            self.notify("Gemma Assistant", "Microphone setup failed.")

    def _extract_after_wake_phrase(self, text):
        normalized = normalize_text(text)
        for phrase in self.config.get("wake_phrases", []):
            phrase_norm = normalize_text(phrase)
            if phrase_norm and phrase_norm in normalized:
                return normalized.split(phrase_norm, 1)[1].strip()
        return None

    def _handle_final_text(self, final_text):
        self.logger.info("Heard: %s", final_text)
        if not self._should_accept_audio():
            return

        if self.force_next_command:
            self.force_next_command = False
            self._dispatch_command(final_text)
            return

        if self.awaiting_command:
            self.awaiting_command = False
            self.awaiting_since = None
            self._dispatch_command(final_text)
            return

        remainder = self._extract_after_wake_phrase(final_text)
        if remainder is None:
            return

        if remainder:
            self._dispatch_command(remainder)
        else:
            self.awaiting_command = True
            self.awaiting_since = time.time()
            self._refresh_idle_status()
            self.notify(
                "Gemma Assistant",
                "Listening for your request..." if not self.router.use_arabic else "سامعاك، قولي طلبك.",
            )

    def _dispatch_command(self, text):
        if self.busy:
            return
        self.busy = True
        self.reset_requested = True
        self.set_status(f"Heard: {text}")
        self.worker_thread = threading.Thread(target=self._run_command, args=(text,), daemon=True)
        self.worker_thread.start()

    def _run_command(self, text):
        try:
            result = self.router.route(text)
            if result.kind == "pause":
                self.listener_enabled = False
                self.awaiting_command = False
                self.force_next_command = False
            if result.reply:
                self.notify("Gemma Assistant", result.reply)
                if self.config.get("speak_replies", True):
                    self.speaker.enabled = True
                    self.speaker.speak(result.reply, self.config.get("voice", "ar-EG-SalmaNeural"))
        except Exception as exc:
            self.logger.exception("Command execution failed: %s", exc)
            self.notify("Gemma Assistant", self.router.say("Something went wrong.", "حصلت مشكلة وانا بنفذ الطلب."))
        finally:
            self.busy = False
            self.reset_requested = True
            self._refresh_idle_status()

    def toggle_listening(self, icon=None, menu_item=None):
        self.listener_enabled = not self.listener_enabled
        self.awaiting_command = False
        self.awaiting_since = None
        self.force_next_command = False
        self.reset_requested = True
        self._refresh_idle_status()
        self.notify("Gemma Assistant", "Listening resumed." if self.listener_enabled else "Listening paused.")

    def listen_for_next_command(self, icon=None, menu_item=None):
        self.awaiting_command = False
        self.awaiting_since = None
        self.force_next_command = True
        self.listener_enabled = True
        self.reset_requested = True
        self._refresh_idle_status()
        self.notify("Gemma Assistant", "Say your request now." if not self.router.use_arabic else "قولي طلبك دلوقتي.")

    def test_voice(self, icon=None, menu_item=None):
        voice = self.config.get("voice", "ar-EG-SalmaNeural")
        sample = VOICE_SAMPLES.get(voice, "Hello from Zaki.")
        threading.Thread(target=self.speaker.speak, args=(sample, voice), daemon=True).start()

    def open_config(self, icon=None, menu_item=None):
        os.startfile(str(CONFIG_PATH))

    def reload_config(self, icon=None, menu_item=None):
        self.config = load_config()
        self.router.update_config(self.config)
        self.current_language = self.config.get("language", "ar-EG")
        self.listener_enabled = bool(self.config.get("listen_on_startup", True))
        self._start_room_presence_thread()
        self.reset_requested = True
        self.awaiting_command = False
        self.awaiting_since = None
        self.force_next_command = False
        self.set_status("Config reloaded")
        self.notify("Gemma Assistant", "Configuration reloaded.")
        self._refresh_idle_status()

    def open_folder(self, icon=None, menu_item=None):
        os.startfile(str(APP_DIR))

    def quit_app(self, icon=None, menu_item=None):
        self.set_status("Shutting down")
        self.shutdown_event.set()
        self.listener_enabled = False
        self.force_next_command = False
        self.awaiting_command = False
        self.speaker.stop()
        try:
            pygame.mixer.quit()
        except Exception:
            pass
        if self.icon:
            self.icon.stop()


def run_self_test():
    logger = setup_logging()
    config = load_config()
    router = DesktopCommandRouter(config, logger)
    kinect_status = {
        "pykinect_available": PYKINECT_AVAILABLE,
        "sensor_opened": False,
    }

    if PYKINECT_AVAILABLE:
        runtime = None
        try:
            runtime = PyKinectRuntime.PyKinectRuntime(PyKinectV2.FrameSourceTypes_Body)
            kinect_status["sensor_opened"] = True
            kinect_status["max_body_count"] = runtime.max_body_count
        except Exception as exc:
            kinect_status["error"] = str(exc)
        finally:
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:
                    pass

    diagnostics = {
        "config_path": str(CONFIG_PATH),
        "log_path": str(LOG_PATH),
        "language": config.get("language"),
        "voice": config.get("voice"),
        "wake_phrases": config.get("wake_phrases"),
        "room_presence_enabled": config.get("room_presence_enabled"),
        "kinect": kinect_status,
        "models": {
            "arabic": str(MODELS_DIR / "vosk-model-ar-mgb2-0.4"),
            "english": str(MODELS_DIR / "vosk-model-small-en-us-0.15"),
        },
        "input_devices": [
            device["name"]
            for device in sd.query_devices()
            if int(device.get("max_input_channels", 0)) > 0
        ],
        "route_samples": {
            "open downloads": router.route("open downloads", dry_run=True).reply,
            "open youtube": router.route("افتح يوتيوب", dry_run=True).reply,
            "time": router.route("الساعة كام", dry_run=True).reply,
        },
    }
    output = json.dumps(diagnostics, ensure_ascii=False, indent=2)
    sys.stdout.buffer.write(output.encode("utf-8"))
    sys.stdout.buffer.write(b"\n")


def main():
    if "--self-test" in sys.argv:
        run_self_test()
        return

    mutex = acquire_single_instance()
    if mutex is None:
        return

    assistant = GemmaTrayAssistant()
    assistant.run()


if __name__ == "__main__":
    main()
