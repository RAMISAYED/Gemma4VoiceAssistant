"""
Reliable Windows speech output for Rami Assistant.

This module keeps the same app-facing interface as the previous TTS backend,
but it now uses the built-in Windows speech stack through PowerShell so the
assistant actually talks reliably.
"""

from __future__ import annotations

import base64
import queue
import re
import subprocess
import threading
from typing import Optional


CREATE_NO_WINDOW = 0x08000000


def _contains_arabic(text: str) -> bool:
    return bool(re.search(r"[\u0600-\u06FF]", text or ""))


def _clean_for_speech(text: str) -> str:
    text = re.sub(r"`{1,3}.*?`{1,3}", " ", text or "", flags=re.S)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"[*_#>]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _truncate_for_speech(text: str, max_chars: int = 260) -> str:
    text = _clean_for_speech(text)
    if len(text) <= max_chars:
        return text
    for sep in (". ", "! ", "? ", "\n", "؟ ", "، "):
        idx = text.find(sep)
        if 0 < idx <= max_chars:
            return text[: idx + 1].strip()
    return text[:max_chars].rsplit(" ", 1)[0].strip() or text[:max_chars].strip()


def _detect_language(text: str, configured_language: str) -> str:
    if (configured_language or "").lower().startswith("ar") or _contains_arabic(text):
        return "ar"
    return "en"


class OpenSourceSpeechOutput:
    """
    App-compatible speech output.

    The class name is kept unchanged to avoid wider app edits.
    """

    def __init__(self, logger, language: str = "en-US", device: str = "cpu"):
        self.logger = logger
        self.enabled = True
        self.language = language or "en-US"
        self.voice_name = ""
        self.device = device

        self._queue: "queue.Queue[Optional[dict]]" = queue.Queue()
        self._state_lock = threading.Lock()
        self._request_id = 0
        self._process_lock = threading.Lock()
        self._current_process: Optional[subprocess.Popen] = None

        self._thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="windows-tts-worker",
        )
        self._thread.start()

    def configure(self, voice_name: str = "", language: str = "en-US"):
        self.voice_name = (voice_name or "").strip()
        self.language = language or "en-US"

    def warmup(self):
        self.logger.info("Windows speech backend ready.")

    def stop(self):
        with self._state_lock:
            self._request_id += 1
        self._terminate_current_process()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except Exception:
                break

    def shutdown(self):
        self.stop()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def speak(self, text, voice=""):
        if not self.enabled:
            return
        trimmed = _truncate_for_speech(str(text or ""))
        if not trimmed:
            return
        language = _detect_language(trimmed, self.language)
        with self._state_lock:
            self._request_id += 1
            request_id = self._request_id
        self._terminate_current_process()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except Exception:
                break
        requested_voice = (voice or self.voice_name or "").strip()
        self.logger.info(
            "Windows speech queued: request=%s lang=%s chars=%d",
            request_id,
            language,
            len(trimmed),
        )
        self._queue.put(
            {
                "id": request_id,
                "text": trimmed,
                "language": language,
                "voice": requested_voice,
            }
        )

    def _is_current(self, request_id: int) -> bool:
        with self._state_lock:
            return request_id == self._request_id

    def _terminate_current_process(self):
        with self._process_lock:
            proc = self._current_process
            self._current_process = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except Exception:
            pass

    def _build_powershell_script(self, text: str, language: str, voice_name: str) -> str:
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
        requested_voice = voice_name.replace("'", "''")
        culture = "ar" if language == "ar" else "en"
        rate = "-1" if language == "ar" else "0"
        return rf"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$targetCulture = '{culture}'
$requestedVoice = '{requested_voice}'
$voices = $synth.GetInstalledVoices() | ForEach-Object {{ $_.VoiceInfo }}
$selected = $null
if ($requestedVoice) {{
  $selected = $voices | Where-Object {{
    $_.Name -eq $requestedVoice -or $_.Description -like "*$requestedVoice*"
  }} | Select-Object -First 1
}}
if (-not $selected -and $targetCulture -eq 'ar') {{
  $selected = $voices | Where-Object {{
    $_.Culture.TwoLetterISOLanguageName -eq 'ar' -or
    $_.Name -match 'Arabic|Hoda|Naayf' -or
    $_.Description -match 'Arabic|Hoda|Naayf'
  }} | Select-Object -First 1
}}
if (-not $selected -and $targetCulture -eq 'en') {{
  $selected = $voices | Where-Object {{
    $_.Culture.TwoLetterISOLanguageName -eq 'en'
  }} | Select-Object -First 1
}}
if ($selected) {{
  $synth.SelectVoice($selected.Name)
}}
$synth.Rate = {rate}
$synth.Volume = 100
$synth.Speak($text)
$synth.Dispose()
"""

    def _speak_windows(self, request_id: int, text: str, language: str, voice_name: str):
        if not self._is_current(request_id):
            self.logger.info("Windows speech stale before start: request=%s", request_id)
            return

        script = self._build_powershell_script(text, language, voice_name)
        self.logger.info(
            "Windows speech speak: lang=%s chars=%d",
            language,
            len(text),
        )
        proc = subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        with self._process_lock:
            self._current_process = proc

        _, stderr = proc.communicate()
        with self._process_lock:
            if self._current_process is proc:
                self._current_process = None

        if not self._is_current(request_id):
            self.logger.info("Windows speech stale after finish: request=%s", request_id)
            return
        if proc.returncode not in (0, None):
            raise RuntimeError(stderr.strip() or f"PowerShell speech failed with code {proc.returncode}")
        self.logger.info("Windows speech finished: request=%s", request_id)

    def _worker_loop(self):
        while True:
            item = self._queue.get()
            if item is None:
                break
            request_id = int(item.get("id", 0))
            text = item["text"]
            language = item["language"]
            voice_name = item.get("voice", "")
            try:
                self._speak_windows(request_id, text, language, voice_name)
            except Exception as exc:
                self.logger.exception("Windows speech failed: %s", exc)
