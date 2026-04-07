import asyncio
import json
import os
import pathlib
import tempfile
import urllib.error
import urllib.request
from http.server import HTTPServer, SimpleHTTPRequestHandler

try:
    import edge_tts
except ImportError:  # pragma: no cover - dependency is installed locally
    edge_tts = None


APP_DIR = pathlib.Path(__file__).resolve().parent
OLLAMA_API = "http://127.0.0.1:11434/api/chat"
MODEL_NAME = "gemma4:e4b"
TTS_ENABLED = edge_tts is not None
DEFAULT_VOICE = "ar-EG-SalmaNeural"
VOICE_OPTIONS = [
    {
        "id": "ar-EG-SalmaNeural",
        "label": "Egyptian Arabic - Salma",
        "lang": "ar-EG",
    },
    {
        "id": "ar-EG-ShakirNeural",
        "label": "Egyptian Arabic - Shakir",
        "lang": "ar-EG",
    },
    {
        "id": "en-US-AriaNeural",
        "label": "English - Aria",
        "lang": "en-US",
    },
    {
        "id": "en-US-JennyNeural",
        "label": "English - Jenny",
        "lang": "en-US",
    },
]


async def synthesize_speech(text, voice, rate="+0%"):
    communicator = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    file_descriptor, temp_path = tempfile.mkstemp(suffix=".mp3")
    os.close(file_descriptor)

    try:
        pathlib.Path(temp_path).unlink(missing_ok=True)
        await communicator.save(temp_path)
        return pathlib.Path(temp_path).read_bytes()
    finally:
        pathlib.Path(temp_path).unlink(missing_ok=True)


class VoiceAssistantHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(APP_DIR), **kwargs)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.path = "/index.html"
        elif self.path == "/health":
            self._send_json(
                {
                    "status": "ok",
                    "model": MODEL_NAME,
                    "tts_enabled": TTS_ENABLED,
                    "default_voice": DEFAULT_VOICE,
                    "voices": VOICE_OPTIONS,
                }
            )
            return

        return super().do_GET()

    def do_POST(self):
        if self.path == "/api/chat":
            self._handle_chat()
            return

        if self.path == "/api/tts":
            self._handle_tts()
            return

        self.send_error(404, "Not found")

    def _handle_chat(self):
        payload = self._read_json_body()
        if payload is None:
            return

        messages = payload.get("messages", [])
        if not isinstance(messages, list) or not messages:
            self._send_json({"error": "A non-empty messages array is required."}, status=400)
            return

        ollama_payload = {
            "model": MODEL_NAME,
            "messages": messages,
            "stream": False,
        }

        request = urllib.request.Request(
            OLLAMA_API,
            data=json.dumps(ollama_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                raw = response.read().decode("utf-8")
                data = json.loads(raw)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            self._send_json(
                {"error": "Ollama returned an error.", "detail": detail},
                status=502,
            )
            return
        except Exception as exc:
            self._send_json(
                {
                    "error": "Could not reach Ollama. Make sure the local service is running.",
                    "detail": str(exc),
                },
                status=502,
            )
            return

        reply = data.get("message", {}).get("content", "").strip()
        self._send_json({"reply": reply, "raw": data})

    def _handle_tts(self):
        if not TTS_ENABLED:
            self._send_json({"error": "Speech output is not installed."}, status=503)
            return

        payload = self._read_json_body()
        if payload is None:
            return

        text = str(payload.get("text", "")).strip()
        voice = str(payload.get("voice", DEFAULT_VOICE)).strip() or DEFAULT_VOICE
        rate = str(payload.get("rate", "+0%")).strip() or "+0%"

        if not text:
            self._send_json({"error": "Text is required for speech synthesis."}, status=400)
            return

        try:
            audio_bytes = asyncio.run(synthesize_speech(text=text, voice=voice, rate=rate))
        except Exception as exc:
            self._send_json(
                {"error": "Text-to-speech failed.", "detail": str(exc)},
                status=502,
            )
            return

        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(len(audio_bytes)))
        self.end_headers()
        self.wfile.write(audio_bytes)

    def _read_json_body(self):
        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length)

        try:
            return json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body."}, status=400)
            return None

    def log_message(self, format, *args):
        return

    def _send_json(self, payload, status=200):
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def main():
    server = HTTPServer(("127.0.0.1", 8765), VoiceAssistantHandler)
    print("Gemma 4 voice assistant running at http://127.0.0.1:8765")
    server.serve_forever()


if __name__ == "__main__":
    main()
