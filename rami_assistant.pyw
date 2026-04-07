"""
rami_assistant.pyw  —  Rami Desktop Assistant GUI
CustomTkinter-based modern dark UI with:
  • Chat bubbles with streaming token display
  • Start/Pause/Listen-Once/Stop-Speaking controls
  • Win+Shift+R hotkey for clipboard assist
  • Clipboard monitoring with toast notifications
  • Screen awareness (Vision AI via llava)
  • PowerShell PC queries
  • Notes tab (view/add/delete persisted notes)
  • Memory tab (conversation history with search)
  • Settings tab (all config options)
  • System tray (minimize to tray, not close)
  • Startup diagnostics with warning banners
"""

import json
import os
import queue
import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
import numpy as np
import sounddevice as sd
from tkinter import messagebox

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
import rami_core as core
import rami_oss_speech as oss_speech

# ── CustomTkinter global theme ───────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

COLORS = {
    "bg":       "#0d1117",
    "panel":    "#161b22",
    "card":     "#21262d",
    "border":   "#30363d",
    "accent":   "#e85d26",
    "accent2":  "#2f81f7",
    "green":    "#3fb950",
    "yellow":   "#d29922",
    "gray":     "#6e7681",
    "text":     "#e6edf3",
    "subtext":  "#8b949e",
    "user_bg":  "#1f3a5c",
    "rami_bg":  "#1e2a1e",
    "sys_bg":   "#2a2218",
    "warn_bg":  "#2a1e0a",
}

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo"]
VOICES_LIST    = [core.AUTO_TTS_VOICE]
LANGUAGES      = ["en-US", "ar-EG"]


class RamiApp(ctk.CTk):

    # ── Init ──────────────────────────────────────────────────────────────────

    def __init__(self, mutex):
        super().__init__()
        self._mutex  = mutex
        self.config  = core.load_config()
        self.logger  = core.setup_logging()
        self.memory  = core.RamiMemory(self.logger)
        self.speaker = oss_speech.OpenSourceSpeechOutput(
            self.logger,
            language=self.config.get("language", "en-US"),
            device="cpu",
        )

        # Phase 6: workspace indexer (its own DB connection, WAL-safe)
        self._ws_indexer = core.WorkspaceIndexer(core.MEMORY_DB_PATH, self.logger)

        self.router  = core.DesktopCommandRouter(
            self.config, self.logger, self.memory,
            on_stream_token=self._on_stream_token,
            on_ps_status=self._on_ps_status,
            workspace_indexer=self._ws_indexer,
        )

        self.ui_queue       = queue.Queue()
        self.audio_queue    = queue.Queue()
        self.shutdown_event = threading.Event()

        self.listener_enabled = bool(self.config.get("listen_on_startup", False))
        self.busy             = False
        self.awaiting_command = False
        self.awaiting_since   = None
        self.force_next       = False
        self.reset_requested  = True
        self.current_language = self.config.get("language", "en-US")

        self._stream_buffer     = []
        self._stream_tag        = None
        self._hotkey_registered = False
        self._input_focused     = False
        self._ps_running        = False
        self._settings_syncing  = False

        # Clipboard monitor
        self._clipboard_last    = ""

        # Phase 6: git status and active model display
        self._git_branch        = ""
        self._git_has_changes   = False
        self._active_model_lbl  = ""

        # Phase 6: pending diff state (file_path, proposed_content)
        self._pending_diff_path    = ""
        self._pending_diff_content = ""

        # System tray
        self._tray = None

        self._whisper_stt   = None
        self._vosk_stt      = None
        self._input_devices = []
        self._refresh_input_devices()
        self._normalize_runtime_config()
        self.speaker.configure(
            voice_name=self.config.get("voice", ""),
            language=self.config.get("language", "en-US"),
        )
        self.speaker.warmup()
        self.router.update_config(self.config)

        # Run startup diagnostics before UI is interactive
        self._startup_checks = core.run_startup_diagnostics(self.config)

        # Window
        self.title("Rami Assistant")
        self.geometry("1280x820")
        self.minsize(1000, 680)
        self.configure(fg_color=COLORS["bg"])
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()

        # Post startup warnings as system bubbles
        for label, ok, detail in self._startup_checks:
            if not ok:
                self._post_system(f"⚠ {label}: {detail}", warn=True)

        self._post_system("Rami Assistant is ready. Use chat or click Start Listening.")
        self._refresh_status()

        if self.listener_enabled:
            self._start_listener_thread()

        self._register_hotkey()
        self._start_clipboard_monitor_thread()
        self._setup_tray()
        self._start_workspace_indexer_thread()   # Phase 6
        self._refresh_git_status()               # Phase 6: initial git check

        self.after(80, self._drain_ui_queue)

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        # Header
        hdr = ctk.CTkFrame(self, fg_color=COLORS["panel"], corner_radius=0, height=60)
        hdr.pack(fill="x", side="top")
        hdr.pack_propagate(False)

        ctk.CTkLabel(hdr, text="⬡  Rami Assistant", font=("Segoe UI Semibold", 20),
                     text_color=COLORS["accent"]).pack(side="left", padx=20, pady=12)

        self._status_pill = ctk.CTkLabel(hdr, text="● Paused", font=("Segoe UI", 12),
                                          text_color=COLORS["gray"])
        self._status_pill.pack(side="left", padx=16)

        self._ps_label = ctk.CTkLabel(hdr, text="", font=("Segoe UI", 11),
                                       text_color=COLORS["yellow"])
        self._ps_label.pack(side="left", padx=8)

        self._mic_label = ctk.CTkLabel(hdr, text="Mic: –", font=("Segoe UI", 11),
                                        text_color=COLORS["subtext"])
        self._mic_label.pack(side="left", padx=8)

        # Phase 6: model, git, workspace indicators
        self._model_label = ctk.CTkLabel(hdr, text="", font=("Segoe UI", 10),
                                          text_color=COLORS["accent2"])
        self._model_label.pack(side="left", padx=6)

        self._git_label = ctk.CTkLabel(hdr, text="", font=("Segoe UI", 10),
                                        text_color=COLORS["green"])
        self._git_label.pack(side="left", padx=6)

        self._ws_label = ctk.CTkLabel(hdr, text="", font=("Segoe UI", 10),
                                       text_color=COLORS["subtext"])
        self._ws_label.pack(side="left", padx=6)

        ctk.CTkButton(hdr, text="✕ Exit", fg_color="transparent", hover_color="#2d1f1f",
                      text_color=COLORS["subtext"], width=70, command=self._tray_exit
                      ).pack(side="right", padx=12)
        ctk.CTkButton(hdr, text="⊟ Tray", fg_color="transparent", hover_color=COLORS["card"],
                      text_color=COLORS["subtext"], width=70, command=self._on_close
                      ).pack(side="right", padx=4)

        # Body
        body = ctk.CTkFrame(self, fg_color=COLORS["bg"], corner_radius=0)
        body.pack(fill="both", expand=True)

        self._build_sidebar(body)

        self._tabview = ctk.CTkTabview(body, fg_color=COLORS["panel"],
                                        segmented_button_fg_color=COLORS["card"],
                                        segmented_button_selected_color=COLORS["accent"],
                                        segmented_button_unselected_color=COLORS["card"],
                                        segmented_button_selected_hover_color="#c44a1c",
                                        text_color=COLORS["text"])
        self._tabview.pack(side="left", fill="both", expand=True, padx=(0, 12), pady=12)

        self._tabview.add("💬 Chat")
        self._tabview.add("📋 Clipboard")
        self._tabview.add("💻 Code")
        self._tabview.add("📝 Changes")
        self._tabview.add("📝 Notes")
        self._tabview.add("🧠 Memory")
        self._tabview.add("⚙ Settings")

        self._build_chat_tab()
        self._build_clipboard_tab()
        self._build_code_tab()
        self._build_changes_tab()
        self._build_notes_tab()
        self._build_memory_tab()
        self._build_settings_tab()

    def _build_sidebar(self, parent):
        sb = ctk.CTkFrame(parent, fg_color=COLORS["panel"], width=220, corner_radius=12)
        sb.pack(side="left", fill="y", padx=12, pady=12)
        sb.pack_propagate(False)

        ctk.CTkLabel(sb, text="Controls", font=("Segoe UI Semibold", 13),
                     text_color=COLORS["subtext"]).pack(pady=(16, 8))

        self._btn_listen = ctk.CTkButton(
            sb, text="▶  Start Listening",
            fg_color=COLORS["accent2"], hover_color="#1a6ecf",
            command=self.start_listening, corner_radius=8, height=40)
        self._btn_listen.pack(fill="x", padx=14, pady=(4, 0))

        ctk.CTkButton(sb, text="⏸  Pause Listening",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self.pause_listening, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(6, 0))

        ctk.CTkButton(sb, text="🎙  Listen Once",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self.listen_once, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(6, 0))

        ctk.CTkButton(sb, text="⏹  Stop Speaking",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self.speaker.stop, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(6, 0))

        ctk.CTkButton(sb, text="🔊  Test Voice",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._test_voice, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(6, 0))

        ctk.CTkFrame(sb, fg_color=COLORS["border"], height=1).pack(fill="x", padx=14, pady=16)

        ctk.CTkLabel(sb, text="Quick Actions", font=("Segoe UI Semibold", 13),
                     text_color=COLORS["subtext"]).pack(pady=(0, 8))

        ctk.CTkButton(sb, text="📸  Screenshot",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._do_screenshot, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="📎  Clipboard Assist",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._clipboard_assist, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="👁  See My Screen",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._do_screen_ai, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="🔇  Mute Volume",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=core.mute_volume, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="🔒  Lock PC",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=core.lock_pc, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="🔬  Diagnose Error",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._diagnose_from_clipboard, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkButton(sb, text="🗂  Index Workspace",
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      command=self._trigger_workspace_reindex, corner_radius=8, height=36,
                      text_color=COLORS["text"]).pack(fill="x", padx=14, pady=(0, 6))

        ctk.CTkFrame(sb, fg_color=COLORS["border"], height=1).pack(fill="x", padx=14, pady=8)

        ctk.CTkLabel(sb, text="Win+Shift+R → Clipboard Assist",
                     font=("Segoe UI", 9), text_color=COLORS["gray"],
                     wraplength=190).pack(padx=14, pady=(0, 4))

    def _build_chat_tab(self):
        tab = self._tabview.tab("💬 Chat")
        tab.configure(fg_color=COLORS["panel"])

        self._chat_frame = ctk.CTkScrollableFrame(
            tab, fg_color=COLORS["bg"], corner_radius=8)
        self._chat_frame.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        # Input row
        inp = ctk.CTkFrame(tab, fg_color=COLORS["panel"], corner_radius=0)
        inp.pack(fill="x", padx=12, pady=8)

        self._chat_entry = ctk.CTkEntry(
            inp, placeholder_text="Type a message or ask a question...",
            fg_color=COLORS["card"], border_color=COLORS["border"],
            text_color=COLORS["text"], font=("Segoe UI", 13), height=42)
        self._chat_entry.pack(side="left", fill="x", expand=True)
        self._chat_entry.bind("<Return>", self._send_chat)
        # Bug 3: track focus to suppress hotkey while typing
        self._chat_entry.bind("<FocusIn>",  lambda e: setattr(self, "_input_focused", True))
        self._chat_entry.bind("<FocusOut>", lambda e: setattr(self, "_input_focused", False))

        ctk.CTkButton(inp, text="👁", width=42, height=42,
                      fg_color=COLORS["card"], hover_color=COLORS["border"],
                      text_color=COLORS["subtext"],
                      command=self._do_screen_ai).pack(side="left", padx=(4, 0))

        ctk.CTkButton(inp, text="Send →", width=90, height=42,
                      fg_color=COLORS["accent"], hover_color="#c44a1c",
                      command=self._send_chat).pack(side="left", padx=(8, 0))

    def _build_clipboard_tab(self):
        tab = self._tabview.tab("📋 Clipboard")
        tab.configure(fg_color=COLORS["panel"])

        ctk.CTkLabel(tab, text="Clipboard Assistant",
                     font=("Segoe UI Semibold", 16), text_color=COLORS["text"]
                     ).pack(padx=16, pady=(16, 4), anchor="w")
        ctk.CTkLabel(tab,
                     text="Read what's in your clipboard, then ask Rami to summarize, translate, explain, or rewrite it.",
                     font=("Segoe UI", 11), text_color=COLORS["subtext"],
                     wraplength=700).pack(padx=16, anchor="w")

        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(padx=16, pady=12, anchor="w")
        ctk.CTkButton(btn_row, text="Read Clipboard", fg_color=COLORS["accent2"],
                      command=self._read_clipboard).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row, text="Summarize", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: self._clipboard_action("Summarize this text concisely")
                      ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row, text="Explain", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: self._clipboard_action("Explain this simply")
                      ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row, text="Fix Grammar", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: self._clipboard_action("Fix the grammar and improve the writing")
                      ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row, text="Translate to Arabic", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: self._clipboard_action("Translate this text to Egyptian Arabic")
                      ).pack(side="left")

        self._clip_preview = ctk.CTkTextbox(
            tab, fg_color=COLORS["card"], text_color=COLORS["subtext"],
            font=("Segoe UI", 11), height=120, corner_radius=8, border_color=COLORS["border"])
        self._clip_preview.pack(fill="x", padx=16, pady=(0, 8))
        self._clip_preview.insert("end", "(clipboard content will appear here)")
        self._clip_preview.configure(state="disabled")

        ctk.CTkLabel(tab, text="Custom instruction:", font=("Segoe UI", 11),
                     text_color=COLORS["subtext"]).pack(padx=16, anchor="w")
        custom_row = ctk.CTkFrame(tab, fg_color="transparent")
        custom_row.pack(fill="x", padx=16, pady=(4, 0))
        self._clip_custom_entry = ctk.CTkEntry(
            custom_row, placeholder_text="e.g. 'Write a reply to this email'",
            fg_color=COLORS["card"], border_color=COLORS["border"],
            text_color=COLORS["text"], height=38)
        self._clip_custom_entry.pack(side="left", fill="x", expand=True)
        self._clip_custom_entry.bind(
            "<Return>", lambda e: self._clipboard_action(self._clip_custom_entry.get()))
        ctk.CTkButton(custom_row, text="Go", width=60, fg_color=COLORS["accent"],
                      command=lambda: self._clipboard_action(self._clip_custom_entry.get())
                      ).pack(side="left", padx=(8, 0))

        ctk.CTkLabel(tab, text="Result:", font=("Segoe UI Semibold", 12),
                     text_color=COLORS["text"]).pack(padx=16, pady=(12, 4), anchor="w")
        self._clip_result = ctk.CTkTextbox(
            tab, fg_color=COLORS["card"], text_color=COLORS["text"],
            font=("Segoe UI", 12), corner_radius=8, border_color=COLORS["border"])
        self._clip_result.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._clip_result.configure(state="disabled")

    def _build_code_tab(self):
        tab = self._tabview.tab("💻 Code")
        tab.configure(fg_color=COLORS["panel"])

        hdr = ctk.CTkFrame(tab, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(16, 8))
        ctk.CTkLabel(hdr, text="Code Execution", font=("Segoe UI Semibold", 16),
                     text_color=COLORS["text"]).pack(side="left")
        ctk.CTkButton(hdr, text="Run Clipboard Code", fg_color=COLORS["accent2"],
                      command=self._run_clipboard_code
                      ).pack(side="left", padx=(16, 0))
        ctk.CTkButton(hdr, text="🔬 Diagnose Error", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=self._diagnose_from_clipboard).pack(side="left", padx=(8, 0))
        ctk.CTkButton(hdr, text="Clear", fg_color=COLORS["card"],
                      text_color=COLORS["subtext"],
                      command=self._clear_code_output).pack(side="right")

        ctk.CTkLabel(tab, text="Output:", font=("Segoe UI Semibold", 12),
                     text_color=COLORS["subtext"]).pack(padx=16, anchor="w")
        self._code_output = ctk.CTkTextbox(
            tab, fg_color=COLORS["card"], text_color=COLORS["green"],
            font=("Consolas", 11), corner_radius=8, border_color=COLORS["border"])
        self._code_output.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        self._code_output.configure(state="disabled")

    def _build_changes_tab(self):
        tab = self._tabview.tab("📝 Changes")
        tab.configure(fg_color=COLORS["panel"])

        hdr = ctk.CTkFrame(tab, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(16, 8))
        ctk.CTkLabel(hdr, text="Proposed File Changes", font=("Segoe UI Semibold", 16),
                     text_color=COLORS["text"]).pack(side="left")

        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(0, 8))
        self._apply_btn = ctk.CTkButton(
            btn_row, text="✓ Apply Changes", fg_color=COLORS["green"],
            hover_color="#2a7a35", text_color=COLORS["text"],
            command=self._apply_pending_diff, state="disabled")
        self._apply_btn.pack(side="left", padx=(0, 8))
        self._reject_btn = ctk.CTkButton(
            btn_row, text="✕ Reject", fg_color="#3a1a1a",
            hover_color="#5a2a2a", text_color="#ff7b7b",
            command=self._reject_pending_diff, state="disabled")
        self._reject_btn.pack(side="left", padx=(0, 8))
        self._copy_diff_btn = ctk.CTkButton(
            btn_row, text="Copy Diff", fg_color=COLORS["card"],
            text_color=COLORS["text"],
            command=self._copy_diff_to_clipboard, state="disabled")
        self._copy_diff_btn.pack(side="left")

        self._diff_file_label = ctk.CTkLabel(tab, text="No pending changes.",
                                              font=("Segoe UI", 11),
                                              text_color=COLORS["subtext"])
        self._diff_file_label.pack(padx=16, anchor="w", pady=(0, 4))

        # Use tk.Text for colored diff display
        import tkinter as tk
        diff_frame = ctk.CTkFrame(tab, fg_color=COLORS["card"], corner_radius=8)
        diff_frame.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._diff_text = tk.Text(
            diff_frame, bg=COLORS["card"], fg=COLORS["text"],
            font=("Consolas", 10), relief="flat", wrap="none",
            insertbackground=COLORS["text"], selectbackground=COLORS["border"])
        sb = tk.Scrollbar(diff_frame, command=self._diff_text.yview,
                          bg=COLORS["panel"], troughcolor=COLORS["card"])
        self._diff_text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._diff_text.pack(fill="both", expand=True, padx=4, pady=4)
        # Configure diff color tags
        self._diff_text.tag_configure("add",    background="#0d2818", foreground="#3fb950")
        self._diff_text.tag_configure("del",    background="#2d0a0a", foreground="#f85149")
        self._diff_text.tag_configure("header", background="#1a1f2e", foreground="#58a6ff")
        self._diff_text.tag_configure("ctx",    foreground="#6e7681")
        self._diff_text.configure(state="disabled")

    def _build_notes_tab(self):
        tab = self._tabview.tab("📝 Notes")
        tab.configure(fg_color=COLORS["panel"])

        ctk.CTkLabel(tab, text="Memory Notes", font=("Segoe UI Semibold", 16),
                     text_color=COLORS["text"]).pack(padx=16, pady=(16, 4), anchor="w")
        ctk.CTkLabel(tab, text="Rami remembers notes across sessions. Say 'remember X' or add below.",
                     font=("Segoe UI", 11), text_color=COLORS["subtext"]).pack(padx=16, anchor="w")

        add_row = ctk.CTkFrame(tab, fg_color="transparent")
        add_row.pack(fill="x", padx=16, pady=12)
        self._note_entry = ctk.CTkEntry(add_row, placeholder_text="Add a note...",
                                         fg_color=COLORS["card"], border_color=COLORS["border"],
                                         text_color=COLORS["text"], height=38)
        self._note_entry.pack(side="left", fill="x", expand=True)
        self._note_entry.bind("<Return>", self._add_note_manual)
        ctk.CTkButton(add_row, text="Save", width=70, fg_color=COLORS["accent2"],
                      command=self._add_note_manual).pack(side="left", padx=(8, 0))

        btn_row2 = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row2.pack(fill="x", padx=16, pady=(0, 8))
        ctk.CTkButton(btn_row2, text="Refresh", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=self._refresh_notes).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btn_row2, text="Delete Last", fg_color="#3a1a1a",
                      text_color="#ff7b7b",
                      command=self._delete_last_note).pack(side="left")

        self._notes_box = ctk.CTkTextbox(
            tab, fg_color=COLORS["card"], text_color=COLORS["text"],
            font=("Segoe UI", 12), corner_radius=8, border_color=COLORS["border"])
        self._notes_box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._notes_box.configure(state="disabled")
        self._refresh_notes()

    def _build_memory_tab(self):
        tab = self._tabview.tab("🧠 Memory")
        tab.configure(fg_color=COLORS["panel"])

        ctk.CTkLabel(tab, text="Conversation Memory", font=("Segoe UI Semibold", 16),
                     text_color=COLORS["text"]).pack(padx=16, pady=(16, 4), anchor="w")

        search_row = ctk.CTkFrame(tab, fg_color="transparent")
        search_row.pack(fill="x", padx=16, pady=(0, 8))
        self._mem_search_entry = ctk.CTkEntry(
            search_row, placeholder_text="Search conversations...",
            fg_color=COLORS["card"], border_color=COLORS["border"],
            text_color=COLORS["text"], height=36)
        self._mem_search_entry.pack(side="left", fill="x", expand=True)
        self._mem_search_entry.bind("<Return>", self._search_memory)
        ctk.CTkButton(search_row, text="Search", width=80, fg_color=COLORS["accent2"],
                      command=self._search_memory).pack(side="left", padx=(8, 0))
        ctk.CTkButton(search_row, text="All", width=50, fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=self._refresh_memory).pack(side="left", padx=(4, 0))
        ctk.CTkButton(search_row, text="Clear All", width=80, fg_color="#3a1a1a",
                      text_color="#ff7b7b",
                      command=self._clear_memory).pack(side="left", padx=(4, 0))

        self._memory_box = ctk.CTkTextbox(
            tab, fg_color=COLORS["card"], text_color=COLORS["text"],
            font=("Segoe UI", 12), corner_radius=8, border_color=COLORS["border"])
        self._memory_box.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self._memory_box.configure(state="disabled")
        self._refresh_memory()

    def _build_settings_tab(self):
        tab = self._tabview.tab("⚙ Settings")
        tab.configure(fg_color=COLORS["panel"])

        sf = ctk.CTkScrollableFrame(tab, fg_color=COLORS["panel"], corner_radius=0)
        sf.pack(fill="both", expand=True)

        def section(label):
            ctk.CTkLabel(sf, text=label, font=("Segoe UI Semibold", 13),
                         text_color=COLORS["subtext"]).pack(padx=20, pady=(16, 4), anchor="w")
            ctk.CTkFrame(sf, fg_color=COLORS["border"], height=1).pack(fill="x", padx=20, pady=(0, 8))

        def row(label, widget_fn):
            r = ctk.CTkFrame(sf, fg_color="transparent")
            r.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(r, text=label, font=("Segoe UI", 12), text_color=COLORS["text"],
                         width=200, anchor="w").pack(side="left")
            w = widget_fn(r)
            w.pack(side="left", fill="x", expand=True)
            return w

        # Startup diagnostics summary
        section("Startup Diagnostics")
        for label, ok, detail in self._startup_checks:
            icon = "✓" if ok else "✗"
            color = COLORS["green"] if ok else COLORS["accent"]
            r = ctk.CTkFrame(sf, fg_color="transparent")
            r.pack(fill="x", padx=20, pady=1)
            ctk.CTkLabel(r, text=f"{icon} {label}:", font=("Segoe UI", 11),
                         text_color=color, width=200, anchor="w").pack(side="left")
            ctk.CTkLabel(r, text=detail, font=("Segoe UI", 10),
                         text_color=COLORS["subtext"], anchor="w").pack(side="left")

        # Helper: auto-save when a setting changes
        def _on_combo_change(_val=None):
            try:
                self._autosave_settings()
            except Exception:
                pass

        def _bind_entry_autosave(widget):
            widget.bind("<FocusOut>", self._autosave_settings, add="+")
            widget.bind("<Return>", self._autosave_settings, add="+")

        # Identity
        section("Identity")
        self._s_name     = row("Assistant name", lambda p: ctk.CTkEntry(p, fg_color=COLORS["card"], text_color=COLORS["text"]))
        self._s_language = row("Language", lambda p: ctk.CTkComboBox(p, values=LANGUAGES, fg_color=COLORS["card"], text_color=COLORS["text"], dropdown_fg_color=COLORS["card"], command=_on_combo_change))
        self._s_voice    = row("Voice", lambda p: ctk.CTkComboBox(p, values=VOICES_LIST, fg_color=COLORS["card"], text_color=COLORS["text"], dropdown_fg_color=COLORS["card"], command=_on_combo_change))
        self._s_wake     = row("Wake phrases (comma-separated)", lambda p: ctk.CTkEntry(p, fg_color=COLORS["card"], text_color=COLORS["text"]))
        _bind_entry_autosave(self._s_name)
        _bind_entry_autosave(self._s_wake)

        # STT
        section("Speech Recognition")
        self._s_whisper_model = row("Whisper model", lambda p: ctk.CTkComboBox(p, values=WHISPER_MODELS, fg_color=COLORS["card"], text_color=COLORS["text"], dropdown_fg_color=COLORS["card"], command=_on_combo_change))

        # Mic dropdown: shows "index: name [api]"
        mic_values = [d[1] for d in self._input_devices] or ["(no devices found)"]
        self._s_mic = row("Microphone", lambda p: ctk.CTkComboBox(
            p, values=mic_values, fg_color=COLORS["card"],
            text_color=COLORS["text"], dropdown_fg_color=COLORS["card"],
            command=_on_combo_change))

        self._s_timeout = row("Listen timeout (seconds)", lambda p: ctk.CTkEntry(p, fg_color=COLORS["card"], text_color=COLORS["text"], width=80))
        _bind_entry_autosave(self._s_timeout)
        ctk.CTkLabel(sf, text="Whisper: tiny/base = fast. small/medium = better. large-v3-turbo = best.",
                     font=("Segoe UI", 10), text_color=COLORS["gray"],
                     wraplength=680).pack(padx=20, anchor="w", pady=(0, 4))

        # LLM
        section("Language Model")
        # Model ComboBoxes populated from live Ollama installed list
        installed_models = core.query_ollama_models() or ["(no models found)"]
        vision_models = [m for m in installed_models
                         if any(k in m.lower() for k in ("llava", "vision", "bakllava"))]
        if not vision_models:
            vision_models = [core.VISION_MODEL_PLACEHOLDER]
        self._s_model = row("Ollama model", lambda p: ctk.CTkComboBox(
            p, values=installed_models, fg_color=COLORS["card"],
            text_color=COLORS["text"], dropdown_fg_color=COLORS["card"],
            command=_on_combo_change))
        _vm = vision_models  # capture for lambda closure
        self._s_vision_model = row("Vision model (for screen)", lambda p: ctk.CTkComboBox(
            p, values=_vm, fg_color=COLORS["card"],
            text_color=COLORS["text"], dropdown_fg_color=COLORS["card"],
            command=_on_combo_change))
        self._s_context  = row("Context turns (memory)", lambda p: ctk.CTkEntry(p, fg_color=COLORS["card"], text_color=COLORS["text"], width=80))
        _bind_entry_autosave(self._s_context)
        ctk.CTkLabel(sf, text="Vision model must support images (llava, bakllava, etc).",
                     font=("Segoe UI", 10), text_color=COLORS["gray"],
                     wraplength=680).pack(padx=20, anchor="w", pady=(0, 4))

        # Phase 6: Workspace
        section("Code Assistant — Workspace")
        self._s_workspace = row("Workspace root folder",
            lambda p: ctk.CTkEntry(p, fg_color=COLORS["card"], text_color=COLORS["text"]))
        _bind_entry_autosave(self._s_workspace)
        ctk.CTkLabel(sf, text="Folder scanned for code files (.py/.js/.ts etc). "
                     "Rami searches it for context when answering coding questions.",
                     font=("Segoe UI", 10), text_color=COLORS["gray"],
                     wraplength=680).pack(padx=20, anchor="w", pady=(0, 4))

        # Behavior
        section("Behavior")
        chk_row = ctk.CTkFrame(sf, fg_color="transparent")
        chk_row.pack(fill="x", padx=20, pady=4)
        self._s_speak   = ctk.CTkSwitch(chk_row, text="Speak replies (TTS)",
                                         button_color=COLORS["accent2"], button_hover_color="#1a6ecf",
                                         text_color=COLORS["text"], command=self._autosave_settings)
        self._s_speak.pack(side="left", padx=(0, 24))
        self._s_startup = ctk.CTkSwitch(chk_row, text="Start listening on open",
                                         button_color=COLORS["accent2"], button_hover_color="#1a6ecf",
                                         text_color=COLORS["text"], command=self._autosave_settings)
        self._s_startup.pack(side="left")

        # Buttons
        btns = ctk.CTkFrame(sf, fg_color="transparent")
        btns.pack(padx=20, pady=16, anchor="w")
        ctk.CTkButton(btns, text="Save Settings", fg_color=COLORS["accent2"],
                      command=self._save_settings).pack(side="left", padx=(0, 12))
        ctk.CTkButton(btns, text="Reload", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=self._reload_settings).pack(side="left", padx=(0, 12))
        ctk.CTkButton(btns, text="Open Config File", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: os.startfile(str(core.CONFIG_PATH))).pack(side="left", padx=(0, 12))
        ctk.CTkButton(btns, text="Open Log", fg_color=COLORS["card"],
                      text_color=COLORS["text"],
                      command=lambda: os.startfile(str(core.LOG_PATH))).pack(side="left")

        self._sync_settings_from_config()

    # ── Chat bubble helpers ───────────────────────────────────────────────────

    def _post_bubble(self, speaker, text, *, tag=None, warn=False):
        ts = datetime.now().strftime("%H:%M")
        is_user = speaker.lower() == "you"
        is_rami = speaker.lower() == "rami"
        is_sys  = not is_user and not is_rami

        if is_sys:
            bg     = COLORS["warn_bg"] if warn else COLORS["sys_bg"]
            fg     = COLORS["yellow"] if warn else COLORS["subtext"]
            align  = "center"
            prefix = f"[{ts}] ⓘ "
        elif is_user:
            bg     = COLORS["user_bg"]
            fg     = COLORS["text"]
            align  = "e"
            prefix = f"[{ts}] You\n"
        else:
            bg     = COLORS["rami_bg"]
            fg     = COLORS["text"]
            align  = "w"
            prefix = f"[{ts}] Rami\n"

        bubble = ctk.CTkFrame(self._chat_frame, fg_color=bg, corner_radius=10)
        bubble.pack(fill="x" if is_sys else None,
                    anchor=align,
                    padx=(8, 50) if is_user else (50, 8) if is_rami else 8,
                    pady=4)

        label = ctk.CTkLabel(
            bubble, text=prefix + text,
            font=("Segoe UI", 12), text_color=fg,
            wraplength=560, justify="left", padx=12, pady=8)
        label.pack()
        if tag:
            label._prefix = prefix
        self._scroll_chat()
        return label if tag else None

    def _scroll_chat(self):
        self.after(50, lambda: self._chat_frame._parent_canvas.yview_moveto(1.0)
                   if hasattr(self._chat_frame, "_parent_canvas") else None)

    def _post_system(self, text, warn=False):
        self._post_bubble("System", text, warn=warn)

    # ── Stream token callback (called from worker thread) ────────────────────

    def _on_stream_token(self, token):
        self.ui_queue.put(("_stream_append", token))

    def _on_ps_status(self, running):
        """Called from router thread when PowerShell starts/stops."""
        self._ps_running = running
        self._schedule(lambda: self._ps_label.configure(
            text="⚙ Running PowerShell…" if running else ""))

    def _stream_start(self):
        self._stream_buffer = []
        lbl = self._post_bubble("Rami", "▌", tag="stream")
        self._stream_tag = lbl

    def _stream_append_ui(self, token):
        self._stream_buffer.append(token)
        if self._stream_tag:
            full = "".join(self._stream_buffer)
            self._stream_tag.configure(text=self._stream_tag._prefix + full + " ▌")
            self._scroll_chat()

    def _stream_finish(self):
        if self._stream_tag:
            full = "".join(self._stream_buffer)
            self._stream_tag.configure(text=self._stream_tag._prefix + full)
            self._stream_tag = None
        self._stream_buffer = []

    # ── UI queue drain ────────────────────────────────────────────────────────

    def _drain_ui_queue(self):
        while True:
            try:
                item = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, tuple) and item[0] == "_stream_append":
                self._stream_append_ui(item[1])
            elif callable(item):
                item()
        if not self.shutdown_event.is_set():
            self.after(80, self._drain_ui_queue)

    def _schedule(self, fn, *args):
        if args:
            self.ui_queue.put(lambda: fn(*args))
        else:
            self.ui_queue.put(fn)

    # ── Status bar ────────────────────────────────────────────────────────────

    def _refresh_status(self):
        dev = self._preferred_device()
        if dev is not None and self._input_devices:
            for idx, name in self._input_devices:
                if idx == dev:
                    self._mic_label.configure(text=f"Mic: {name[:35]}")
                    break
        else:
            mic_name = self.config.get("input_device_name") or "Default mic"
            self._mic_label.configure(text=f"Mic: {mic_name[:30]}")

        if self.busy:
            self._status_pill.configure(text="● Thinking…", text_color=COLORS["yellow"])
        elif self.awaiting_command:
            self._status_pill.configure(text="● Wake heard – say command", text_color=COLORS["yellow"])
        elif self.force_next:
            self._status_pill.configure(text="● Listen once", text_color=COLORS["yellow"])
        elif self.listener_enabled:
            self._status_pill.configure(text="● Listening", text_color=COLORS["green"])
        else:
            self._status_pill.configure(text="● Paused", text_color=COLORS["gray"])

    # ── Listening control ─────────────────────────────────────────────────────

    def start_listening(self):
        self.listener_enabled = True
        self.awaiting_command = False
        self.force_next = False
        self.reset_requested = True
        self._start_listener_thread()
        self._post_system("Listening started. Say the wake phrase to activate.")
        self._schedule(self._refresh_status)

    def pause_listening(self):
        self.listener_enabled = False
        self.awaiting_command = False
        self.force_next = False
        self.reset_requested = True
        self._post_system("Listening paused.")
        self._schedule(self._refresh_status)

    def listen_once(self):
        self.listener_enabled = True
        self.force_next = True
        self.reset_requested = True
        self._start_listener_thread()
        self._post_system("Say your command now.")
        self._schedule(self._refresh_status)

    # ── Voice test ────────────────────────────────────────────────────────────

    def _test_voice(self):
        voice = self.config.get("voice", "")
        sample = core.sample_text_for_voice(voice, self.config.get("language", "en-US"))
        self.speaker.speak(sample, voice)

    # ── Quick actions ─────────────────────────────────────────────────────────

    def _do_screenshot(self):
        def _do():
            path = core.take_screenshot()
            self._schedule(self._post_system, f"Screenshot saved: {path.name}")
        threading.Thread(target=_do, daemon=True).start()

    def _do_screen_ai(self):
        """Capture screen and send to vision model."""
        if self.busy:
            return
        prompt = "Describe what you see on the screen in detail."
        self.busy = True
        self._schedule(self._stream_start)
        self._schedule(self._refresh_status)
        self._schedule(self._post_bubble, "You", "👁 What do you see on my screen?")

        def _run():
            try:
                b64 = core.capture_screen_base64()
                if not b64:
                    self._schedule(self._stream_finish)
                    self._schedule(self._post_system,
                                   "Screen capture failed. Install Pillow or check display settings.")
                    return
                result = self.router._chat_local_stream(prompt, image_b64=b64)
                self._schedule(self._stream_finish)
                if self.config.get("speak_replies", True):
                    self.speaker.speak(result[:300], self.config.get("voice", ""))
            except Exception as exc:
                self.logger.exception("Screen AI failed: %s", exc)
                self._schedule(self._stream_finish)
                self._schedule(self._post_system, f"Screen AI error: {exc}")
            finally:
                self.busy = False
                self.reset_requested = True
                self._schedule(self._refresh_status)

        threading.Thread(target=_run, daemon=True).start()

    def _clipboard_assist(self):
        clip = core.get_clipboard()
        if not clip.strip():
            self._post_system("Clipboard is empty. Copy some text first.")
            return
        self._tabview.set("📋 Clipboard")
        self._read_clipboard()

    # ── Clipboard tab actions ─────────────────────────────────────────────────

    def _read_clipboard(self):
        text = core.get_clipboard()
        self._clip_preview.configure(state="normal")
        self._clip_preview.delete("1.0", "end")
        self._clip_preview.insert("end", text[:3000] if text else "(empty)")
        self._clip_preview.configure(state="disabled")

    def _clipboard_action(self, instruction):
        if not instruction.strip():
            return
        clip = core.get_clipboard()
        if not clip.strip():
            self._show_clip_result("Clipboard is empty.")
            return
        prompt = f"{instruction}:\n\n{clip[:3000]}"
        self._show_clip_result("Working…")

        def _run():
            result_parts = []
            def _tok(t):
                result_parts.append(t)
                self._schedule(self._show_clip_result, "".join(result_parts))
            old_cb = self.router.on_stream_token
            self.router.on_stream_token = _tok
            try:
                self.router._chat_local_stream(prompt)
            finally:
                self.router.on_stream_token = old_cb

        threading.Thread(target=_run, daemon=True).start()

    def _show_clip_result(self, text):
        self._clip_result.configure(state="normal")
        self._clip_result.delete("1.0", "end")
        self._clip_result.insert("end", text)
        self._clip_result.configure(state="disabled")

    # ── Notes tab ─────────────────────────────────────────────────────────────

    def _refresh_notes(self):
        notes = self.memory.get_notes(50)
        self._notes_box.configure(state="normal")
        self._notes_box.delete("1.0", "end")
        if notes:
            for content, created in reversed(notes):
                ts = created[:16].replace("T", " ")
                self._notes_box.insert("end", f"[{ts}]  {content}\n\n")
        else:
            self._notes_box.insert("end", "No notes yet. Say 'remember X' or add one above.")
        self._notes_box.configure(state="disabled")

    def _add_note_manual(self, event=None):
        text = self._note_entry.get().strip()
        if not text:
            return
        self.memory.save_note(text)
        self._note_entry.delete(0, "end")
        self._post_system(f"Saved note: {text[:60]}")
        self._refresh_notes()

    def _delete_last_note(self):
        if self.memory.delete_last_note():
            self._post_system("Last note deleted.")
        else:
            self._post_system("No notes to delete.")
        self._refresh_notes()

    # ── Memory tab ────────────────────────────────────────────────────────────

    def _refresh_memory(self, event=None):
        rows = self.memory.get_recent_conversations(limit=40)
        self._render_memory_rows(rows)

    def _search_memory(self, event=None):
        q = self._mem_search_entry.get().strip()
        if not q:
            self._refresh_memory()
            return
        rows = self.memory.search_conversations(q)
        self._render_memory_rows(rows)

    def _render_memory_rows(self, rows):
        self._memory_box.configure(state="normal")
        self._memory_box.delete("1.0", "end")
        if not rows:
            self._memory_box.insert("end", "No conversations found.")
        else:
            for role, content, ts in rows:
                speaker = "You" if role == "user" else "Rami"
                ts_fmt = ts[:16].replace("T", " ") if ts else ""
                self._memory_box.insert("end", f"[{ts_fmt}] {speaker}: {content}\n\n")
        self._memory_box.configure(state="disabled")

    def _clear_memory(self):
        if messagebox.askyesno("Rami Assistant",
                               "Clear all conversation history? This cannot be undone."):
            self.memory.clear_conversations()
            self.router.history = []
            self._post_system("Conversation memory cleared.")
            self._refresh_memory()

    # ── Settings tab ─────────────────────────────────────────────────────────

    def _autosave_settings(self, event=None):
        if self._settings_syncing:
            return
        self._save_settings(show_message=False)

    def _sync_settings_from_config(self):
        self._settings_syncing = True
        try:
            self._s_name.delete(0, "end")
            self._s_name.insert(0, self.config.get("assistant_name", "Rami"))
            self._s_language.set(self.config.get("language", "en-US"))
            voice = core.normalize_tts_voice_choice(self.config.get("voice", ""))
            if voice not in VOICES_LIST:
                voice = VOICES_LIST[0]
            self._s_voice.set(voice)
            self._s_wake.delete(0, "end")
            self._s_wake.insert(0, ", ".join(self.config.get("wake_phrases", [])))
            self._s_whisper_model.set(self.config.get("whisper_model", "base"))

            # Mic dropdown: prefer a working endpoint for the saved device name.
            saved_idx = self.config.get("input_device_index", -1)
            saved_name = self.config.get("input_device_name", "")
            saved_api = self.config.get("input_device_api", "")
            resolved_idx = core.find_working_device_index(
                saved_name,
                required_api=saved_api or None,
            ) if saved_name else None
            preferred_indices = [idx for idx in (saved_idx, resolved_idx) if isinstance(idx, int) and idx >= 0]
            found = False
            for preferred_idx in preferred_indices:
                for i, disp in self._input_devices:
                    if i == preferred_idx:
                        self._s_mic.set(disp)
                        found = True
                        break
                if found:
                    break
            if not found and self._input_devices:
                for i, disp in self._input_devices:
                    if saved_name and saved_name.lower() in disp.lower():
                        self._s_mic.set(disp)
                        found = True
                        break
            if not found and self._input_devices:
                self._s_mic.set(self._input_devices[0][1])

            self._s_timeout.delete(0, "end")
            self._s_timeout.insert(0, str(self.config.get("listen_timeout_seconds", 10)))

            # Model ComboBoxes
            model = self.config.get("ollama_model", "")
            self._s_model.set(model)
            vision_model = self.config.get("vision_model", "") or core.VISION_MODEL_PLACEHOLDER
            self._s_vision_model.set(vision_model)
            self._s_context.delete(0, "end")
            self._s_context.insert(0, str(self.config.get("context_turns", 6)))
            self._s_workspace.delete(0, "end")
            self._s_workspace.insert(0, self.config.get("workspace_root",
                                                          str(core.SPECIAL_FOLDERS["desktop"])))

            if self.config.get("speak_replies", True):
                self._s_speak.select()
            else:
                self._s_speak.deselect()
            if self.config.get("listen_on_startup", False):
                self._s_startup.select()
            else:
                self._s_startup.deselect()
        finally:
            self._settings_syncing = False

    def _collect_settings(self):
        wakes = [w.strip() for w in self._s_wake.get().split(",") if w.strip()] or ["rami"]
        c = dict(self.config)
        c["assistant_name"]         = self._s_name.get().strip() or "Rami"
        c["language"]               = self._s_language.get()
        c["voice"]                  = core.normalize_tts_voice_choice(self._s_voice.get())
        c["wake_phrases"]           = wakes
        c["whisper_model"]          = self._s_whisper_model.get()

        # Parse selected mic: format is "index: name [api]"
        mic_sel = self._s_mic.get()
        mic_idx = -1
        mic_name = mic_sel
        mic_api = ""
        for idx, disp in self._input_devices:
            if disp == mic_sel:
                mic_idx = idx
                # Extract just the device name (between ": " and " [")
                parts = mic_sel.split(": ", 1)
                if len(parts) > 1:
                    mic_name = parts[1].split(" [")[0].strip()
                if "[" in mic_sel and "]" in mic_sel:
                    mic_api = mic_sel.split("[", 1)[1].split("]", 1)[0].strip()
                break
        c["input_device_index"]     = mic_idx
        c["input_device_name"]      = mic_name
        c["input_device_api"]       = mic_api
        c["listen_timeout_seconds"] = max(3, int(self._s_timeout.get() or 10))
        c["ollama_model"]           = self._s_model.get().strip()
        vision_model = self._s_vision_model.get().strip()
        c["vision_model"]           = "" if vision_model == core.VISION_MODEL_PLACEHOLDER else vision_model
        c["context_turns"]          = max(2, int(self._s_context.get() or 6))
        c["speak_replies"]          = bool(self._s_speak.get())
        c["listen_on_startup"]      = bool(self._s_startup.get())
        c["workspace_root"]         = self._s_workspace.get().strip() or str(core.SPECIAL_FOLDERS["desktop"])
        return c

    def _save_settings(self, show_message=True):
        try:
            new_cfg = self._collect_settings()
        except Exception as exc:
            messagebox.showerror("Rami Assistant", f"Could not read settings: {exc}")
            return
        self.config = core.save_config(new_cfg)
        self.router.update_config(self.config)
        self.current_language = self.config.get("language", "en-US")
        self.speaker.enabled  = bool(self.config.get("speak_replies", True))
        self.speaker.configure(
            voice_name=self.config.get("voice", ""),
            language=self.config.get("language", "en-US"),
        )
        self.reset_requested  = True
        self._whisper_stt     = None   # force model reload
        if show_message:
            self._post_system("Settings saved.")
        self._schedule(self._refresh_status)

    def _reload_settings(self):
        self.config = core.load_config()
        self._refresh_input_devices()
        self._normalize_runtime_config()
        self._sync_settings_from_config()
        self.router.update_config(self.config)
        self.current_language = self.config.get("language", "en-US")
        self.speaker.enabled = bool(self.config.get("speak_replies", True))
        self.speaker.configure(
            voice_name=self.config.get("voice", ""),
            language=self.config.get("language", "en-US"),
        )
        self._whisper_stt = None
        self._post_system("Settings reloaded from disk.")

    # ── Chat send ─────────────────────────────────────────────────────────────

    def _send_chat(self, event=None):
        text = self._chat_entry.get().strip()
        if not text or self.busy:
            return
        self._chat_entry.delete(0, "end")
        self._post_bubble("You", text)
        self._dispatch(text)

    # ── Audio listener ────────────────────────────────────────────────────────

    def _refresh_input_devices(self):
        self._input_devices = core.list_input_devices()

    def _normalize_runtime_config(self):
        updated = dict(self.config)
        changed = False

        mic_name = updated.get("input_device_name", "").strip()
        mic_api = updated.get("input_device_api", "").strip()
        saved_idx = int(updated.get("input_device_index", -1) or -1)
        if saved_idx >= 0 and core.probe_input_device(saved_idx):
            meta = core.describe_input_device(saved_idx)
            if meta:
                resolved_name = (meta.get("name", "") or "").strip()
                resolved_api = (meta.get("api", "") or "").strip()
                if resolved_name and not mic_name:
                    updated["input_device_name"] = resolved_name
                    changed = True
                if resolved_api and resolved_api != mic_api:
                    updated["input_device_api"] = resolved_api
                    changed = True
        elif mic_name:
            resolved_idx = core.find_working_device_index(mic_name, required_api=mic_api or None)
            if resolved_idx is not None and resolved_idx != updated.get("input_device_index", -1):
                updated["input_device_index"] = resolved_idx
                changed = True
            if resolved_idx is not None:
                meta = core.describe_input_device(resolved_idx)
                resolved_api = (meta.get("api", "") or "").strip()
                if resolved_api and resolved_api != mic_api:
                    updated["input_device_api"] = resolved_api
                    changed = True

        normalized_voice = core.normalize_tts_voice_choice(updated.get("voice", ""))
        if normalized_voice != updated.get("voice", ""):
            updated["voice"] = normalized_voice
            changed = True

        vision_text = updated.get("vision_model", "").strip().lower()
        if "none installed" in vision_text and "ollama pull llava" in vision_text:
            updated["vision_model"] = ""
            changed = True

        if changed:
            self.config = core.save_config(updated)

    def _preferred_device(self):
        """Return integer device index or None for system default."""
        saved_idx = self.config.get("input_device_index", -1)
        if saved_idx >= 0:
            self.logger.info(
                "Preferred mic from saved index: idx=%s api=%s name=%s",
                saved_idx,
                self.config.get("input_device_api", ""),
                self.config.get("input_device_name", ""),
            )
            return saved_idx
        want = self.config.get("input_device_name", "").strip()
        want_api = self.config.get("input_device_api", "").strip()
        if want:
            idx = core.find_working_device_index(want, required_api=want_api or None)
            if idx is not None:
                self.logger.info(
                    "Preferred mic resolved by name/api: idx=%s api=%s name=%s",
                    idx,
                    want_api,
                    want,
                )
                if idx != self.config.get("input_device_index", -1):
                    self.config["input_device_index"] = idx
                    meta = core.describe_input_device(idx)
                    if meta.get("api"):
                        self.config["input_device_api"] = meta["api"]
                    core.save_config(self.config)
                return idx
        # Auto-detect Kinect mic
        for i, disp in self._input_devices:
            if ("xbox nui sensor" in disp.lower() or "kinect" in disp.lower()) and core.probe_input_device(i):
                return i
        return None  # system default

    def _get_whisper(self):
        if self._whisper_stt is None:
            device_idx = self._preferred_device()
            self._whisper_stt = core.WhisperSTT(
                model_name  = self.config.get("whisper_model", "base"),
                language    = self.config.get("language", "en-US"),
                logger      = self.logger,
                device_name = self.config.get("input_device_name", ""),
            )
        return self._whisper_stt

    def _should_accept(self):
        if self.shutdown_event.is_set() or self.busy:
            return False
        if self.force_next or self.awaiting_command:
            return True
        return self.listener_enabled

    def _clear_audio_queue(self):
        while True:
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                return

    def _audio_cb(self, indata, frames, time_info, status):
        if status:
            self.logger.debug("Audio status: %s", status)
        if self._should_accept():
            self.audio_queue.put(bytes(indata))

    def _start_listener_thread(self):
        if (hasattr(self, "_listener_thread")
                and self._listener_thread
                and self._listener_thread.is_alive()):
            return
        self._listener_thread = threading.Thread(target=self._listener_loop, daemon=True)
        self._listener_thread.start()

    def _listener_loop(self):
        if core.FASTER_WHISPER_AVAILABLE:
            self._listener_loop_whisper()
        elif core.VOSK_AVAILABLE:
            self._listener_loop_vosk()
        else:
            self._schedule(self._post_system,
                           "No STT engine available. Install faster-whisper or vosk.")

    def _listener_loop_whisper(self):
        SAMPLE_RATE       = 16000
        BLOCK_SIZE        = 1600
        SILENCE_RMS       = 200
        SPEECH_RMS        = 600
        PRE_ROLL_BLOCKS   = 4
        MIN_SPEECH_BLOCKS = 8
        MAX_RECORD_SEC    = 15
        MAX_SILENCE_SEC   = 1.5

        whisper = self._get_whisper()
        pre_roll = []
        recording = []
        in_speech = False
        silence_blocks = 0
        max_silence_blocks = int(MAX_SILENCE_SEC * SAMPLE_RATE / BLOCK_SIZE)
        max_blocks         = int(MAX_RECORD_SEC   * SAMPLE_RATE / BLOCK_SIZE)

        # Bug 1: use integer device index, not name string
        device = self._preferred_device()

        # Bug 1: query device's actual channel count — Kinect mic array is multi-channel
        # and will reject channels=1 with PaErrorCode -9998.
        try:
            dev_info = sd.query_devices(device, 'input') if device is not None \
                       else sd.query_devices(None, 'input')
            n_channels = max(1, int(dev_info.get('max_input_channels', 1)))
        except Exception:
            n_channels = 1
        self.logger.info("Opening mic: device=%s channels=%d", device, n_channels)

        retry_count = 0
        while retry_count < 3:
            try:
                with sd.RawInputStream(
                    samplerate=SAMPLE_RATE, blocksize=BLOCK_SIZE,
                    dtype="int16", channels=n_channels,
                    device=device, callback=self._audio_cb,
                ):
                    self.reset_requested = False
                    retry_count = 0  # reset on success
                    while not self.shutdown_event.is_set():
                        if self.awaiting_command and self.awaiting_since:
                            timeout = max(3, int(self.config.get("listen_timeout_seconds", 10)))
                            if (time.time() - self.awaiting_since) > timeout:
                                self.awaiting_command = False
                                self.awaiting_since   = None
                                self._schedule(self._refresh_status)

                        if self.reset_requested:
                            self._clear_audio_queue()
                            in_speech = False
                            recording = []
                            pre_roll  = []
                            self.reset_requested = False
                            continue

                        try:
                            data = self.audio_queue.get(timeout=0.2)
                        except queue.Empty:
                            continue

                        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                        # Bug 1: downmix multichannel to mono for VAD and Whisper
                        if n_channels > 1:
                            samples = samples.reshape(-1, n_channels).mean(axis=1)
                        rms = float(np.sqrt(np.mean(samples ** 2))) if len(samples) > 0 else 0.0

                        if not self._should_accept():
                            in_speech = False
                            recording = []
                            pre_roll  = []
                            continue

                        if not in_speech:
                            pre_roll.append(samples)
                            if len(pre_roll) > PRE_ROLL_BLOCKS:
                                pre_roll.pop(0)
                            if rms > SPEECH_RMS:
                                in_speech = True
                                silence_blocks = 0
                                recording = list(pre_roll)
                        else:
                            recording.append(samples)
                            if rms < SILENCE_RMS:
                                silence_blocks += 1
                            else:
                                silence_blocks = 0

                            if ((silence_blocks >= max_silence_blocks
                                    and len(recording) >= MIN_SPEECH_BLOCKS)
                                    or len(recording) >= max_blocks):
                                audio_np = np.concatenate(recording) / 32768.0
                                in_speech = False
                                recording = []
                                pre_roll  = []
                                silence_blocks = 0

                                text = whisper.transcribe_audio(audio_np)
                                if text:
                                    self.logger.info("Whisper heard: %s", text)
                                    self._handle_final_text(text)
                break  # clean exit
            except Exception as exc:
                retry_count += 1
                self.logger.warning("Whisper listener error (attempt %d/3): %s", retry_count, exc)
                if retry_count >= 3:
                    # Bug 1: after 3 failures, show non-blocking banner only once
                    self._schedule(self._post_system,
                                   "Microphone unavailable — go to Settings to select a device.",
                                   warn=True)
                    break
                time.sleep(1)

    def _listener_loop_vosk(self):
        from vosk import KaldiRecognizer
        import json as _json
        SAMPLE_RATE = 16000
        device = self._preferred_device()

        # Bug 1: query device channels (same fix as Whisper loop)
        try:
            dev_info = sd.query_devices(device, 'input') if device is not None \
                       else sd.query_devices(None, 'input')
            n_channels = max(1, int(dev_info.get('max_input_channels', 1)))
        except Exception:
            n_channels = 1

        while not self.shutdown_event.is_set():
            try:
                vosk = core.VoskSTT(self.current_language, self.logger)
                model = vosk.get_model()
                recognizer = KaldiRecognizer(model, SAMPLE_RATE)
                recognizer.SetWords(False)
                self.reset_requested = False

                with sd.RawInputStream(
                    samplerate=SAMPLE_RATE, blocksize=8000,
                    dtype="int16", channels=n_channels,
                    device=device, callback=self._audio_cb,
                ):
                    while not self.shutdown_event.is_set():
                        if self.awaiting_command and self.awaiting_since:
                            timeout = max(3, int(self.config.get("listen_timeout_seconds", 10)))
                            if (time.time() - self.awaiting_since) > timeout:
                                self.awaiting_command = False
                                self.awaiting_since   = None
                                self._schedule(self._refresh_status)
                        if self.reset_requested:
                            self._clear_audio_queue()
                            break
                        try:
                            data = self.audio_queue.get(timeout=0.2)
                        except queue.Empty:
                            continue
                        # Bug 1: downmix to mono bytes before feeding to Vosk
                        if n_channels > 1:
                            arr = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                            arr = arr.reshape(-1, n_channels).mean(axis=1)
                            data = arr.astype(np.int16).tobytes()
                        if recognizer.AcceptWaveform(data):
                            result = _json.loads(recognizer.Result())
                            text   = result.get("text", "").strip()
                            if text:
                                self._handle_final_text(text)
                if not self.reset_requested:
                    break
            except Exception as exc:
                self.logger.exception("Vosk listener crashed: %s", exc)
                self._schedule(self._post_system, "Microphone error. Check input device.")
                time.sleep(1)

    # ── Wake phrase + dispatch ─────────────────────────────────────────────────

    def _extract_after_wake(self, text):
        norm = core.normalize_text(text)
        for phrase in self.config.get("wake_phrases", []):
            p = core.normalize_text(phrase)
            if p and p in norm:
                return norm.split(p, 1)[1].strip()
        return None

    def _handle_final_text(self, text):
        self.logger.info("Heard: %s", text)
        if not self._should_accept():
            return

        if self.force_next:
            self.force_next = False
            self._dispatch(text)
            return

        if self.awaiting_command:
            self.awaiting_command = False
            self.awaiting_since   = None
            self._dispatch(text)
            return

        remainder = self._extract_after_wake(text)
        if remainder is None:
            return

        if remainder:
            self._dispatch(remainder)
        else:
            self.awaiting_command = True
            self.awaiting_since   = time.time()
            self._schedule(self._post_system, "Wake phrase heard — say your command.")
            self._schedule(self._refresh_status)

    def _dispatch(self, text):
        if self.busy:
            return
        self.busy = True
        self.reset_requested = True
        self._schedule(self._post_bubble, "You", text)
        self._schedule(self._refresh_status)
        self._schedule(self._stream_start)
        threading.Thread(target=self._run_command, args=(text,), daemon=True).start()

    def _run_command(self, text):
        try:
            result = self.router.route(
                text,
                on_ps_confirm=lambda cmd: messagebox.askyesno(
                    "Rami Assistant",
                    f"This PowerShell command requires confirmation:\n\n{cmd}\n\nRun it?"))
            self._schedule(self._stream_finish)

            # Update model indicator
            if result.active_model:
                self._active_model_lbl = result.active_model
                self._schedule(lambda m=result.active_model:
                               self._model_label.configure(text=f"[{m}]"))

            # Show context files used
            if result.context_files:
                ctx_str = "Context: " + ", ".join(result.context_files[:4])
                self._schedule(self._post_system, ctx_str)

            if result.kind == "pause":
                self.listener_enabled = False
                self.awaiting_command = False
                self.force_next       = False

            # Phase 6: code review — ask for confirmation, then run
            if result.kind == "code_review" and result.code_for_review:
                self._schedule(self._prompt_code_run, result.code_for_review, result.reply)
                return

            # Phase 6: file edit diff — show in Changes tab
            if result.kind == "file_edit" and result.diff_lines:
                self._schedule(self._show_diff, result.diff_lines,
                               result.file_path, result.proposed_content)
                self._schedule(lambda: self._tabview.set("📝 Changes"))

            # Phase 6: git commit message — just show it for user approval
            if result.kind == "git_commit":
                self._schedule(self._post_bubble, "Rami",
                               f"Proposed commit message:\n\n{result.reply}\n\n"
                               "Say 'yes commit' to apply, or edit and re-ask.")

            if result.reply:
                kinds_silent = ("chat", "ps", "vision", "file_edit", "git_commit",
                                "code_review", "workspace")
                if result.kind not in kinds_silent:
                    self._schedule(self._post_bubble, "Rami", result.reply)
                elif result.kind not in ("file_edit", "git_commit", "code_review"):
                    pass  # streamed
                if self.config.get("speak_replies", True) and result.reply:
                    voice = self.config.get("voice", "")
                    speak_text = result.reply[:500]
                    self.speaker.speak(speak_text, voice)
        except Exception as exc:
            self.logger.exception("Command failed: %s", exc)
            self._schedule(self._stream_finish)
            self._schedule(self._post_system, "Something went wrong processing your request.")
        finally:
            self.busy = False
            self.reset_requested = True
            self._schedule(self._refresh_status)

    # ── Clipboard monitor ─────────────────────────────────────────────────────

    def _start_clipboard_monitor_thread(self):
        t = threading.Thread(target=self._clipboard_monitor_loop, daemon=True)
        t.start()

    def _clipboard_monitor_loop(self):
        while not self.shutdown_event.is_set():
            try:
                current = core.get_clipboard()
                if (current != self._clipboard_last
                        and len(current) > 20
                        and current.strip()):
                    self._clipboard_last = current
                    preview = current[:60].replace("\n", " ")
                    self._schedule(self._show_toast,
                                   f"Clipboard updated - say 'use this' to work with it\n\"{preview}...\"")
            except Exception:
                pass
            time.sleep(1)

    def _show_toast(self, msg):
        """Show a brief toast notification at the bottom of the window."""
        try:
            toast = ctk.CTkToplevel(self)
            toast.overrideredirect(True)
            toast.configure(fg_color=COLORS["card"])
            toast.attributes("-topmost", True)

            lbl = ctk.CTkLabel(toast, text=msg, font=("Segoe UI", 11),
                               text_color=COLORS["text"], padx=16, pady=10,
                               wraplength=420)
            lbl.pack()

            self.update_idletasks()
            w = 460
            toast.update_idletasks()
            h = toast.winfo_reqheight()
            x = self.winfo_x() + (self.winfo_width() - w) // 2
            y = self.winfo_y() + self.winfo_height() - h - 20
            toast.geometry(f"{w}x{h}+{x}+{y}")
            toast.after(3500, toast.destroy)
        except Exception:
            pass

    # ── Hotkey Win+Shift+R ─────────────────────────────────────────────────────

    def _register_hotkey(self):
        try:
            import keyboard
            # Bug 3: wrapped to check focus before acting
            keyboard.add_hotkey("windows+shift+r",
                                 self._hotkey_clipboard_assist, suppress=False)
            self._hotkey_registered = True
            self.logger.info("Hotkey Win+Shift+R registered.")
        except Exception as exc:
            self.logger.warning("Could not register hotkey: %s", exc)

    def _hotkey_clipboard_assist(self):
        """Called from keyboard hook thread — thread-safe."""
        # Bug 3: suppress if text input has focus
        if self._input_focused:
            return
        self._schedule(self._clipboard_assist)
        self._schedule(lambda: self._tabview.set("📋 Clipboard"))

    # ── System tray ───────────────────────────────────────────────────────────

    def _setup_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
            img = self._create_tray_icon_img()
            menu = pystray.Menu(
                pystray.MenuItem("Show Window", self._tray_show),
                pystray.MenuItem("Mute / Unmute Mic",
                                 lambda icon, item: self._schedule(self._toggle_mute_tray)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit", lambda icon, item: self._schedule(self._tray_exit)),
            )
            self._tray = pystray.Icon("Rami Assistant", img, "Rami Assistant", menu)
            t = threading.Thread(target=self._tray.run, daemon=True)
            t.start()
            self.logger.info("System tray icon started.")
        except ImportError:
            self.logger.info("pystray not installed — tray icon disabled.")
        except Exception as exc:
            self.logger.warning("Tray setup failed: %s", exc)

    def _create_tray_icon_img(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (64, 64), color="#0d1117")
        draw = ImageDraw.Draw(img)
        draw.ellipse([4, 4, 60, 60], fill="#e85d26")
        draw.ellipse([20, 20, 44, 44], fill="#0d1117")
        return img

    def _tray_show(self, icon=None, item=None):
        self._schedule(self.deiconify)
        self._schedule(self.lift)
        self._schedule(self.focus_force)

    def _toggle_mute_tray(self):
        self.listener_enabled = not self.listener_enabled
        self._refresh_status()
        if self._tray:
            self._tray.title = ("Rami Assistant — Listening"
                                if self.listener_enabled else "Rami Assistant — Muted")

    def _tray_exit(self):
        """Full application exit (from tray menu or Exit button)."""
        if self.shutdown_event.is_set():
            return
        self.shutdown_event.set()
        self.listener_enabled = False
        self.force_next       = False
        self.awaiting_command = False
        try:
            self.speaker.shutdown()
        except Exception:
            self.speaker.stop()
        if self._hotkey_registered:
            try:
                import keyboard
                keyboard.unhook_all_hotkeys()
            except Exception:
                pass
        if self._tray:
            try:
                self._tray.stop()
            except Exception:
                pass
        try:
            import pygame
            pygame.mixer.quit()
        except Exception:
            pass
        self.memory.close()
        try:
            self.destroy()
        except Exception:
            pass

    # ── Close: minimize to tray ───────────────────────────────────────────────

    def _on_close(self):
        """Minimize to tray instead of exiting."""
        if self._tray:
            self.withdraw()
            if self._tray:
                self._tray.title = "Rami Assistant — running in tray"
        else:
            if messagebox.askyesno("Rami Assistant", "Exit Rami Assistant?"):
                self._tray_exit()

    # ══════════════════════════════════════════════════════════════════════════
    # Phase 6 — Code Assistant Methods
    # ══════════════════════════════════════════════════════════════════════════

    # ── Workspace indexer thread ───────────────────────────────────────────────

    def _start_workspace_indexer_thread(self):
        t = threading.Thread(target=self._workspace_indexer_loop, daemon=True)
        t.start()

    def _workspace_indexer_loop(self):
        """Index at startup and every 5 minutes."""
        while not self.shutdown_event.is_set():
            ws = self.config.get("workspace_root", str(core.SPECIAL_FOLDERS["desktop"]))
            n  = self._ws_indexer.index_workspace(ws)
            self._schedule(self._update_workspace_label)
            # Sleep 5 minutes in small intervals so shutdown is responsive
            for _ in range(300):
                if self.shutdown_event.is_set():
                    return
                time.sleep(1)

    def _update_workspace_label(self):
        n  = self._ws_indexer.file_count
        ts = (self._ws_indexer.last_indexed.strftime("%H:%M")
              if self._ws_indexer.last_indexed else "–")
        self._ws_label.configure(text=f"Workspace: {n} files ({ts})")

    def _trigger_workspace_reindex(self):
        self._post_system("Re-indexing workspace…")
        threading.Thread(target=self._do_reindex, daemon=True).start()

    def _do_reindex(self):
        ws = self.config.get("workspace_root", str(core.SPECIAL_FOLDERS["desktop"]))
        n  = self._ws_indexer.index_workspace(ws)
        self._schedule(self._update_workspace_label)
        self._schedule(self._post_system, f"Workspace re-indexed: {n} files.")

    # ── Git status refresh ─────────────────────────────────────────────────────

    def _refresh_git_status(self):
        """Run in background, update header git label."""
        def _check():
            ws = self.config.get("workspace_root", str(core.SPECIAL_FOLDERS["desktop"]))
            branch, has_chg, is_repo = core.get_git_status(ws)
            self._git_branch      = branch
            self._git_has_changes = has_chg
            if is_repo:
                icon  = "●" if has_chg else "○"
                color = COLORS["yellow"] if has_chg else COLORS["green"]
                label = f"{icon} {branch}"
            else:
                label = ""
                color = COLORS["subtext"]
            self._schedule(lambda lb=label, c=color:
                           self._git_label.configure(text=lb, text_color=c))
        threading.Thread(target=_check, daemon=True).start()

    # ── Diff panel (Changes tab) ───────────────────────────────────────────────

    def _show_diff(self, diff_lines: list, file_path: str, proposed_content: str):
        self._pending_diff_path    = file_path
        self._pending_diff_content = proposed_content
        fname = Path(file_path).name if file_path else "file"
        self._diff_file_label.configure(
            text=f"File: {fname}  ({len([l for l in diff_lines if l.startswith('+') and not l.startswith('+++')])} additions, "
                 f"{len([l for l in diff_lines if l.startswith('-') and not l.startswith('---')])} deletions)")
        # Render into the tk.Text widget
        self._diff_text.configure(state="normal")
        self._diff_text.delete("1.0", "end")
        for line in diff_lines:
            if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
                self._diff_text.insert("end", line + "\n", "header")
            elif line.startswith("+"):
                self._diff_text.insert("end", line + "\n", "add")
            elif line.startswith("-"):
                self._diff_text.insert("end", line + "\n", "del")
            else:
                self._diff_text.insert("end", line + "\n", "ctx")
        self._diff_text.configure(state="disabled")
        # Enable action buttons
        self._apply_btn.configure(state="normal")
        self._reject_btn.configure(state="normal")
        self._copy_diff_btn.configure(state="normal")

    def _apply_pending_diff(self):
        if not self._pending_diff_path or not self._pending_diff_content:
            return
        ok, detail = core.write_file_with_backup(
            self._pending_diff_path, self._pending_diff_content)
        if ok:
            fname = Path(self._pending_diff_path).name
            self._post_system(f"✓ Applied — backup saved as {fname}.rami_backup")
        else:
            self._post_system(f"✗ Write failed: {detail}", warn=True)
        self._clear_pending_diff()

    def _reject_pending_diff(self):
        self._post_system("Changes rejected.")
        self._clear_pending_diff()

    def _clear_pending_diff(self):
        self._pending_diff_path    = ""
        self._pending_diff_content = ""
        self._diff_file_label.configure(text="No pending changes.")
        self._diff_text.configure(state="normal")
        self._diff_text.delete("1.0", "end")
        self._diff_text.configure(state="disabled")
        self._apply_btn.configure(state="disabled")
        self._reject_btn.configure(state="disabled")
        self._copy_diff_btn.configure(state="disabled")

    def _copy_diff_to_clipboard(self):
        self._diff_text.configure(state="normal")
        content = self._diff_text.get("1.0", "end")
        self._diff_text.configure(state="disabled")
        core.set_clipboard(content)
        self._post_system("Diff copied to clipboard.")

    # ── Code execution ─────────────────────────────────────────────────────────

    def _prompt_code_run(self, code: str, warning_msg: str = ""):
        """Show confirmation dialog, then run code if approved."""
        preview = code[:1000] + ("\n[...truncated]" if len(code) > 1000 else "")
        msg = f"Run this code?\n\n{preview}"
        if warning_msg:
            msg = f"{warning_msg}\n\n{msg}"
        approved = messagebox.askyesno("Rami Assistant — Run Code", msg)
        if not approved:
            self._post_system("Code execution cancelled.")
            return
        self._post_system("Running code…")
        threading.Thread(target=self._execute_code, args=(code,), daemon=True).start()

    def _execute_code(self, code: str):
        stdout, stderr, exit_code = core.run_python_code(code)
        output = ""
        if stdout:
            output += stdout
        if stderr:
            output += ("\n" if output else "") + f"[stderr]\n{stderr}"
        if not output:
            output = "(no output)"

        self._schedule(self._show_code_output, output)
        self._schedule(lambda: self._tabview.set("💻 Code"))
        self._schedule(self._post_system,
                       f"Code ran — exit code {exit_code}. Output shown in Code tab.")

        # Ask Rami to explain the output
        def _explain():
            reply = self.router._chat_local_stream(
                f"Explain this output (exit code {exit_code}):\n\n{output[:2000]}")
            self._schedule(self._stream_finish)
            self._schedule(self._post_bubble, "Rami", reply)
        threading.Thread(target=_explain, daemon=True).start()

    def _show_code_output(self, text: str):
        self._code_output.configure(state="normal")
        self._code_output.delete("1.0", "end")
        self._code_output.insert("end", text)
        self._code_output.configure(state="disabled")

    def _clear_code_output(self):
        self._code_output.configure(state="normal")
        self._code_output.delete("1.0", "end")
        self._code_output.configure(state="disabled")

    def _run_clipboard_code(self):
        code = core.get_clipboard()
        if not code or not code.strip():
            self._post_system("Clipboard is empty — copy code first.")
            return
        self._prompt_code_run(code)

    # ── Error diagnosis ────────────────────────────────────────────────────────

    def _diagnose_from_clipboard(self):
        clip = core.get_clipboard()
        if not clip or not clip.strip():
            self._post_system("Clipboard is empty. Copy a traceback or error message first.")
            return
        if not core.detect_traceback(clip):
            self._post_system("Clipboard doesn't look like an error traceback. "
                              "Sending it as a general diagnosis request anyway.")
        self._post_bubble("You", "🔬 Diagnose this error (from clipboard)")
        self._dispatch(f"Diagnose this error:\n\n{clip[:3000]}")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    mutex = core.acquire_single_instance()
    if mutex is None:
        try:
            core.setup_logging().info("Duplicate launch blocked: Rami Assistant is already running.")
        except Exception:
            pass
        return

    try:
        core.setup_logging().info("Main start: interpreter=%s argv=%s", sys.executable, sys.argv)
    except Exception:
        pass
    app = RamiApp(mutex)
    app.mainloop()


if __name__ == "__main__":
    main()
