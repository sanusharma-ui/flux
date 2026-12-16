"""Preferences and API credentials modal dialog for FLUX Desktop Assistant."""

from pathlib import Path
import os
import re
import tempfile
from dotenv import set_key
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from backend import config
from backend.services.telegram_access import parse_allowed_ids


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("FLUX — Backend Settings")
        self.resize(600, 560)
        self.setModal(True)
        self._init_ui()
        self._apply_dialog_styles()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        header = QVBoxLayout()
        title = QLabel("FLUX System Settings")
        title.setStyleSheet("color: #F2F2F5; font-size: 17px; font-weight: 800;")
        subtitle = QLabel("Configure Hybrid AI keys (Gemini + Groq), OS safety guardrails, Weather, and Telegram.")
        subtitle.setStyleSheet("color: #A1A1AA; font-size: 12px;")
        header.addWidget(title)
        header.addWidget(subtitle)
        layout.addLayout(header)

        self.tabs = QTabWidget()

        # Tab 1: Hybrid AI (Gemini + Groq)
        ai_tab = QWidget()
        ai_layout = QVBoxLayout(ai_tab)
        ai_layout.setContentsMargins(14, 16, 14, 16)
        ai_layout.setSpacing(10)

        ai_layout.addWidget(QLabel("Gemini API Key (Screen Vision & Live PC Control)"))
        self.gemini_key_input = QLineEdit(config.GEMINI_API_KEY)
        self.gemini_key_input.setEchoMode(QLineEdit.Password)
        self.gemini_key_input.setPlaceholderText("AIza...")
        ai_layout.addWidget(self.gemini_key_input)

        model_row = QHBoxLayout()
        self.gemini_model_input = QLineEdit(config.GEMINI_MODEL)
        self.gemini_model_input.setPlaceholderText("gemini-2.5-flash")
        self.gemini_live_model_input = QLineEdit(config.GEMINI_LIVE_MODEL)
        self.gemini_live_model_input.setPlaceholderText("gemini-3.8-live")
        model_row.addWidget(self.gemini_model_input)
        model_row.addWidget(self.gemini_live_model_input)
        ai_layout.addWidget(QLabel("Gemini Vision Model / Live Stream Model"))
        ai_layout.addLayout(model_row)

        ai_layout.addWidget(QLabel("Groq API Key (Fast Multilingual Chat & Quota Saver)"))
        self.groq_key_input = QLineEdit(config.GROQ_API_KEY)
        self.groq_key_input.setEchoMode(QLineEdit.Password)
        self.groq_key_input.setPlaceholderText("gsk_...")
        ai_layout.addWidget(self.groq_key_input)

        ai_layout.addWidget(QLabel("Groq Model"))
        self.groq_model_input = QLineEdit(config.GROQ_MODEL)
        self.groq_model_input.setPlaceholderText("llama-3.3-70b-versatile")
        ai_layout.addWidget(self.groq_model_input)

        action_row = QHBoxLayout()
        self.show_keys_btn = QPushButton("Show Keys")
        self.show_keys_btn.setFixedWidth(100)
        self.show_keys_btn.clicked.connect(self._toggle_key_visibility)
        action_row.addWidget(self.show_keys_btn)
        action_row.addStretch()
        ai_layout.addLayout(action_row)

        ai_layout.addStretch()
        self.tabs.addTab(ai_tab, "AI Keys (Gemini + Groq)")

        # Tab 2: OS Safety & Weather
        safety_tab = QWidget()
        safety_layout = QVBoxLayout(safety_tab)
        safety_layout.setContentsMargins(14, 16, 14, 16)
        safety_layout.setSpacing(12)

        self.mouse_guard_check = QCheckBox("Mouse Takeover Kill-Switch (moving your mouse stops FLUX instantly)")
        self.mouse_guard_check.setChecked(config.FLUX_MOUSE_TAKEOVER_GUARD)
        safety_layout.addWidget(self.mouse_guard_check)

        self.confirm_sensitive_check = QCheckBox("Ask confirmation before sensitive actions (Send, Delete, Payment)")
        self.confirm_sensitive_check.setChecked(config.FLUX_CONFIRM_SENSITIVE)
        safety_layout.addWidget(self.confirm_sensitive_check)

        safety_layout.addWidget(QLabel("OpenWeather API Key (Optional)"))
        self.weather_key_input = QLineEdit(config.OPENWEATHER_API_KEY)
        self.weather_key_input.setEchoMode(QLineEdit.Password)
        self.weather_key_input.setPlaceholderText("Optional OpenWeatherMap key")
        safety_layout.addWidget(self.weather_key_input)

        safety_layout.addWidget(QLabel("Default City"))
        self.city_input = QLineEdit(config.DEFAULT_CITY)
        self.city_input.setPlaceholderText("e.g. Nagpur, Mumbai, Delhi")
        safety_layout.addWidget(self.city_input)

        safety_layout.addStretch()
        self.tabs.addTab(safety_tab, "Safety & Weather")

        # Tab 3: Telegram
        telegram_tab = QWidget()
        telegram_layout = QVBoxLayout(telegram_tab)
        telegram_layout.setContentsMargins(14, 16, 14, 16)
        telegram_layout.setSpacing(8)
        help_text = QLabel("Create a bot with @BotFather, save its token, connect Telegram, send /id to your bot, then paste your numeric ID below.")
        help_text.setWordWrap(True)
        telegram_layout.addWidget(help_text)
        telegram_layout.addWidget(QLabel("Bot Token (saved in local .env)"))
        self.telegram_token_input = QLineEdit(config.TELEGRAM_BOT_TOKEN)
        self.telegram_token_input.setEchoMode(QLineEdit.Password)
        self.telegram_token_input.setPlaceholderText("123456789:token-from-BotFather")
        telegram_layout.addWidget(self.telegram_token_input)
        telegram_layout.addWidget(QLabel("Allowed User IDs (comma separated)"))
        self.telegram_ids_input = QLineEdit(config.TELEGRAM_ALLOWED_USER_IDS)
        self.telegram_ids_input.setPlaceholderText("Your numeric Telegram user ID")
        telegram_layout.addWidget(self.telegram_ids_input)
        telegram_layout.addWidget(QLabel("Voice Model / Language (empty language = auto-detect)"))
        voice_row = QHBoxLayout()
        self.telegram_model_input = QLineEdit(config.TELEGRAM_WHISPER_MODEL)
        self.telegram_model_input.setPlaceholderText("base")
        self.telegram_language_input = QLineEdit(config.TELEGRAM_VOICE_LANGUAGE)
        self.telegram_language_input.setPlaceholderText("auto / en / hi")
        voice_row.addWidget(self.telegram_model_input)
        voice_row.addWidget(self.telegram_language_input)
        telegram_layout.addLayout(voice_row)
        self.telegram_enabled = QCheckBox("Connect Telegram automatically when FLUX starts")
        self.telegram_enabled.setChecked(config.TELEGRAM_ENABLED)
        telegram_layout.addWidget(self.telegram_enabled)
        telegram_layout.addStretch()
        self.tabs.addTab(telegram_tab, "Telegram")

        # Tab 4: Shortcuts
        shortcuts_tab = QWidget()
        sc_layout = QVBoxLayout(shortcuts_tab)
        sc_layout.setContentsMargins(14, 16, 14, 16)
        cheat_text = QLabel("""
        <table style="width:100%; border-collapse:collapse; color:#D4D4D8; font-size:12px;">
            <tr style="border-bottom: 1px solid #27272A;">
                <td style="padding:7px 0; color:#FFB020; font-weight:bold;">Ctrl + Space</td>
                <td style="padding:7px 0;">Toggle FLUX orb / expanded panel</td>
            </tr>
            <tr style="border-bottom: 1px solid #27272A;">
                <td style="padding:7px 0; color:#FF4D4D; font-weight:bold;">Ctrl + Shift + X</td>
                <td style="padding:7px 0;">Emergency Stop &amp; Pause immediately</td>
            </tr>
            <tr style="border-bottom: 1px solid #27272A;">
                <td style="padding:7px 0; color:#FFB020; font-weight:bold;">Move Mouse Rapidly</td>
                <td style="padding:7px 0;">Mouse takeover kill-switch during PC control</td>
            </tr>
            <tr style="border-bottom: 1px solid #27272A;">
                <td style="padding:7px 0; color:#FFB020; font-weight:bold;">Enter / Shift + Enter</td>
                <td style="padding:7px 0;">Send message / insert newline</td>
            </tr>
            <tr>
                <td style="padding:7px 0; color:#FFB020; font-weight:bold;">Escape (in panel)</td>
                <td style="padding:7px 0;">Collapse FLUX back to floating orb</td>
            </tr>
        </table>
        """)
        cheat_text.setTextFormat(Qt.RichText)
        sc_layout.addWidget(cheat_text)
        sc_layout.addStretch()
        self.tabs.addTab(shortcuts_tab, "Shortcuts")

        layout.addWidget(self.tabs)

        footer = QHBoxLayout()
        footer.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setObjectName("dialogSecondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)

        save_btn = QPushButton("Save Settings")
        save_btn.setObjectName("dialogPrimaryBtn")
        save_btn.clicked.connect(self._save_settings)
        footer.addWidget(save_btn)
        layout.addLayout(footer)

    def _toggle_key_visibility(self):
        show = self.gemini_key_input.echoMode() == QLineEdit.Password
        mode = QLineEdit.Normal if show else QLineEdit.Password
        self.gemini_key_input.setEchoMode(mode)
        self.groq_key_input.setEchoMode(mode)
        self.weather_key_input.setEchoMode(mode)
        self.telegram_token_input.setEchoMode(mode)
        self.show_keys_btn.setText("Hide Keys" if show else "Show Keys")

    def _save_settings(self):
        token = self.telegram_token_input.text().strip()
        allowed_ids = self.telegram_ids_input.text().strip()
        language = self.telegram_language_input.text().strip().lower()
        if language == "auto":
            language = ""
        try:
            parse_allowed_ids(allowed_ids)
            if token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
                raise ValueError("Enter a valid bot token from BotFather.")
            if self.telegram_enabled.isChecked() and not token:
                raise ValueError("Enter a Telegram bot token before enabling automatic connection.")
            if language and not re.fullmatch(r"[a-z]{2,3}", language):
                raise ValueError("Use a language code such as en or hi, or leave it empty.")
        except ValueError as exc:
            QMessageBox.warning(self, "Telegram settings", str(exc))
            return

        settings_map = {
            "GEMINI_API_KEY": self.gemini_key_input.text().strip(),
            "GEMINI_MODEL": self.gemini_model_input.text().strip() or "gemini-2.5-flash",
            "GEMINI_LIVE_MODEL": self.gemini_live_model_input.text().strip() or "gemini-3.8-live",
            "GROQ_API_KEY": self.groq_key_input.text().strip(),
            "GROQ_MODEL": self.groq_model_input.text().strip() or "llama-3.3-70b-versatile",
            "FLUX_MOUSE_TAKEOVER_GUARD": "true" if self.mouse_guard_check.isChecked() else "false",
            "FLUX_CONFIRM_SENSITIVE": "true" if self.confirm_sensitive_check.isChecked() else "false",
            "OPENWEATHER_API_KEY": self.weather_key_input.text().strip(),
            "DEFAULT_CITY": self.city_input.text().strip() or "Nagpur",
            "TELEGRAM_BOT_TOKEN": token,
            "TELEGRAM_ALLOWED_USER_IDS": allowed_ids,
            "TELEGRAM_WHISPER_MODEL": self.telegram_model_input.text().strip() or "base",
            "TELEGRAM_VOICE_LANGUAGE": language,
            "TELEGRAM_ENABLED": "true" if self.telegram_enabled.isChecked() else "false",
        }

        env_path = Path(__file__).resolve().parents[1] / ".env"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", prefix=".env.", suffix=".tmp",
                dir=env_path.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                if env_path.is_file():
                    handle.write(env_path.read_text(encoding="utf-8"))
            for key, value in settings_map.items():
                set_key(str(temporary), key, value, quote_mode="always")
            os.replace(temporary, env_path)
        except Exception:
            QMessageBox.warning(self, "Save failed", "Could not save .env. Check folder permissions.")
            return
        finally:
            if temporary and temporary.exists():
                temporary.unlink()

        bool_keys = {"TELEGRAM_ENABLED", "FLUX_MOUSE_TAKEOVER_GUARD", "FLUX_CONFIRM_SENSITIVE"}
        for key, value in settings_map.items():
            setattr(config, key, value == "true" if key in bool_keys else value)
        self.accept()

    def _apply_dialog_styles(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #0B0B0D;
                color: #F2F2F5;
                font-family: 'Inter', 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #D4D4D8;
                font-size: 12px;
                font-weight: 500;
            }
            QCheckBox {
                color: #E4E4E7;
                font-size: 12px;
                spacing: 8px;
            }
            QLineEdit {
                background-color: #141418;
                color: #F2F2F5;
                border: 1px solid #27272A;
                border-radius: 9px;
                padding: 8px 11px;
                font-size: 13px;
            }
            QLineEdit:focus {
                border-color: #FFB020;
            }
            QTabWidget::pane {
                border: 1px solid #27272A;
                background: #101014;
                border-radius: 10px;
                top: -1px;
            }
            QTabBar::tab {
                background: #141418;
                color: #A1A1AA;
                padding: 8px 14px;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background: #101014;
                color: #FFB020;
                border-bottom: 2px solid #FFB020;
            }
            QPushButton {
                background: #1C1C22;
                color: #F2F2F5;
                border: 1px solid #2E2E36;
                border-radius: 9px;
                padding: 8px 14px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #272730;
            }
            QPushButton#dialogPrimaryBtn {
                background: #FFB020;
                color: #0B0B0D;
                font-weight: 700;
                border: none;
            }
            QPushButton#dialogPrimaryBtn:hover {
                background: #FFC04D;
            }
            QPushButton#dialogSecondaryBtn {
                background: transparent;
                border: 1px solid #2E2E36;
                color: #A1A1AA;
            }
            QPushButton#dialogSecondaryBtn:hover {
                background: #1C1C22;
                color: #F2F2F5;
            }
        """)
