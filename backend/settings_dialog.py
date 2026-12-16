"""Preferences and Diagnostics modal dialog for FLUX Desktop Assistant."""

from pathlib import Path
import os
import re
import tempfile
from dotenv import set_key
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTabWidget, QWidget, QFrame, QMessageBox, QCheckBox
)

from backend import config
from backend.services.telegram_access import parse_allowed_ids


class SettingsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("FLUX — Backend Settings")
        self.resize(620, 600)
        self.setModal(True)
        self._init_ui()
        self._apply_dialog_styles()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

        # Header
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("FLUX System Settings")
        title.setStyleSheet("color: #faf7f2; font-size: 18px; font-weight: 800;")
        subtitle = QLabel("Configure AI providers (Friday, Groq, Gemini), weather keys, and Telegram.")
        subtitle.setStyleSheet("color: #a8a29e; font-size: 12px;")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        layout.addLayout(header)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.setObjectName("settingsTabs")

        # Tab 1: AI Backend
        ai_tab = QWidget()
        ai_layout = QVBoxLayout(ai_tab)
        ai_layout.setContentsMargins(14, 16, 14, 16)
        ai_layout.setSpacing(10)

        ai_layout.addWidget(QLabel("Friday Colab Backend URL (Ngrok)"))
        self.endpoint_input = QLineEdit()
        self.endpoint_input.setText(config.AI_ENDPOINT_URL)
        self.endpoint_input.setPlaceholderText("https://....ngrok-free.dev")
        ai_layout.addWidget(self.endpoint_input)

        ai_layout.addWidget(QLabel("Friday API Key (x-api-key)"))
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.Password)
        self.api_key_input.setText(config.FRIDAY_API_KEY)
        self.api_key_input.setPlaceholderText("Enter FRIDAY_API_KEY")
        ai_layout.addWidget(self.api_key_input)

        test_row = QHBoxLayout()
        self.show_key_btn = QPushButton("Show Keys")
        self.show_key_btn.setFixedWidth(96)
        self.show_key_btn.clicked.connect(self._toggle_key_visibility)
        test_row.addWidget(self.show_key_btn)
        test_row.addStretch()

        self.test_ai_btn = QPushButton("Ping Friday Server")
        self.test_ai_btn.clicked.connect(self._test_ai_connection)
        test_row.addWidget(self.test_ai_btn)
        ai_layout.addLayout(test_row)

        self.groq_enabled = QCheckBox("Enable Groq Fallback")
        self.groq_enabled.setChecked(config.GROQ_ENABLED)
        ai_layout.addWidget(self.groq_enabled)

        ai_layout.addWidget(QLabel("Groq API Key"))
        self.groq_key_input = QLineEdit()
        self.groq_key_input.setEchoMode(QLineEdit.Password)
        self.groq_key_input.setText(config.GROQ_API_KEY)
        self.groq_key_input.setPlaceholderText("gsk_...")
        ai_layout.addWidget(self.groq_key_input)

        ai_layout.addWidget(QLabel("Groq Model"))
        self.groq_model_input = QLineEdit()
        self.groq_model_input.setText(config.GROQ_MODEL)
        self.groq_model_input.setPlaceholderText("llama-3.3-70b-versatile")
        ai_layout.addWidget(self.groq_model_input)

        ai_layout.addWidget(QLabel("Gemini API Key (for Phase 2 Live Screen Vision)"))
        self.gemini_key_input = QLineEdit()
        self.gemini_key_input.setEchoMode(QLineEdit.Password)
        self.gemini_key_input.setText(config.GEMINI_API_KEY)
        self.gemini_key_input.setPlaceholderText("AIza...")
        ai_layout.addWidget(self.gemini_key_input)

        ai_layout.addStretch()
        self.tabs.addTab(ai_tab, "AI Providers")

        # Tab 2: Weather & Tools
        tools_tab = QWidget()
        tools_layout = QVBoxLayout(tools_tab)
        tools_layout.setContentsMargins(14, 16, 14, 16)
        tools_layout.setSpacing(12)

        tools_layout.addWidget(QLabel("OpenWeather API Key"))
        self.weather_key_input = QLineEdit()
        self.weather_key_input.setEchoMode(QLineEdit.Password)
        self.weather_key_input.setText(config.OPENWEATHER_API_KEY)
        self.weather_key_input.setPlaceholderText("Optional OpenWeatherMap Key")
        tools_layout.addWidget(self.weather_key_input)

        tools_layout.addWidget(QLabel("Default City"))
        self.city_input = QLineEdit()
        self.city_input.setText(config.DEFAULT_CITY)
        self.city_input.setPlaceholderText("e.g. Nagpur, Mumbai, London")
        tools_layout.addWidget(self.city_input)

        tools_layout.addStretch()
        self.tabs.addTab(tools_tab, "Weather & Environment")

        telegram_tab = QWidget()
        telegram_layout = QVBoxLayout(telegram_tab)
        telegram_layout.setContentsMargins(14, 16, 14, 16)
        telegram_layout.setSpacing(8)
        help_text = QLabel("Create a bot with @BotFather. Save its token here, connect Telegram, then send /id to your bot. Add your numeric ID below and reconnect to allow tasks. Keep the laptop app running.")
        help_text.setWordWrap(True)
        telegram_layout.addWidget(help_text)
        telegram_layout.addWidget(QLabel("Bot token (kept in local .env)"))
        self.telegram_token_input = QLineEdit(config.TELEGRAM_BOT_TOKEN)
        self.telegram_token_input.setEchoMode(QLineEdit.Password)
        self.telegram_token_input.setPlaceholderText("123456789:token-from-BotFather")
        telegram_layout.addWidget(self.telegram_token_input)
        telegram_layout.addWidget(QLabel("Allowed user IDs (comma separated; empty = setup only)"))
        self.telegram_ids_input = QLineEdit(config.TELEGRAM_ALLOWED_USER_IDS)
        self.telegram_ids_input.setPlaceholderText("Your numeric Telegram user ID")
        telegram_layout.addWidget(self.telegram_ids_input)
        telegram_layout.addWidget(QLabel("Voice model / language (empty language = auto-detect)"))
        voice_row = QHBoxLayout()
        self.telegram_model_input = QLineEdit(config.TELEGRAM_WHISPER_MODEL)
        self.telegram_model_input.setPlaceholderText("base")
        self.telegram_language_input = QLineEdit(config.TELEGRAM_VOICE_LANGUAGE)
        self.telegram_language_input.setPlaceholderText("auto / en / hi")
        voice_row.addWidget(self.telegram_model_input)
        voice_row.addWidget(self.telegram_language_input)
        telegram_layout.addLayout(voice_row)
        self.telegram_enabled = QCheckBox("Connect Telegram automatically when this app starts")
        self.telegram_enabled.setChecked(config.TELEGRAM_ENABLED)
        telegram_layout.addWidget(self.telegram_enabled)
        voice_help = QLabel("Voice notes need requirements-telegram.txt. The first voice note downloads the multilingual model; text works without it. Replies are text. Changes require reconnecting Telegram.")
        voice_help.setWordWrap(True)
        telegram_layout.addWidget(voice_help)
        telegram_layout.addStretch()
        self.tabs.addTab(telegram_tab, "Telegram")

        # Tab 3: Shortcuts & Cheatsheet
        shortcuts_tab = QWidget()
        sc_layout = QVBoxLayout(shortcuts_tab)
        sc_layout.setContentsMargins(14, 16, 14, 16)
        sc_layout.setSpacing(10)

        cheat_text = QLabel("""
        <table style="width:100%; border-collapse:collapse; color:#d6d3d1; font-size:12px;">
            <tr style="border-bottom: 1px solid #292524;">
                <td style="padding:6px 0; color:#f59e0b; font-weight:bold;">Ctrl + Space</td>
                <td style="padding:6px 0;">Toggle FLUX Edge HUD &amp; focus input</td>
            </tr>
            <tr style="border-bottom: 1px solid #292524;">
                <td style="padding:6px 0; color:#f59e0b; font-weight:bold;">Ctrl + Shift + X</td>
                <td style="padding:6px 0;">Emergency Stop / Pause FLUX immediately</td>
            </tr>
            <tr style="border-bottom: 1px solid #292524;">
                <td style="padding:6px 0; color:#f59e0b; font-weight:bold;">Enter / Shift + Enter</td>
                <td style="padding:6px 0;">Send command / insert newline</td>
            </tr>
            <tr style="border-bottom: 1px solid #292524;">
                <td style="padding:6px 0; color:#f59e0b; font-weight:bold;">"Hey Flux"</td>
                <td style="padding:6px 0;">Wake-word trigger for 6-second voice command</td>
            </tr>
            <tr>
                <td style="padding:6px 0; color:#f59e0b; font-weight:bold;">Escape (in HUD)</td>
                <td style="padding:6px 0;">Collapse FLUX back to screen edge</td>
            </tr>
        </table>
        """)
        cheat_text.setTextFormat(Qt.RichText)
        sc_layout.addWidget(cheat_text)
        sc_layout.addStretch()
        self.tabs.addTab(shortcuts_tab, "Keyboard Shortcuts")

        layout.addWidget(self.tabs)

        # Footer Buttons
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
        show = self.api_key_input.echoMode() == QLineEdit.Password
        mode = QLineEdit.Normal if show else QLineEdit.Password
        self.api_key_input.setEchoMode(mode)
        self.groq_key_input.setEchoMode(mode)
        self.gemini_key_input.setEchoMode(mode)
        self.show_key_btn.setText("Hide Keys" if show else "Show Keys")

    def _test_ai_connection(self):
        endpoint = self.endpoint_input.text().strip().rstrip("/")
        key = self.api_key_input.text().strip()
        if not endpoint:
            QMessageBox.warning(self, "Validation", "Please enter a valid Friday backend URL.")
            return

        import requests
        self.test_ai_btn.setEnabled(False)
        self.test_ai_btn.setText("Pinging...")
        try:
            res = requests.post(
                f"{endpoint}/chat",
                json={"message": "ping"},
                headers={"x-api-key": key, "ngrok-skip-browser-warning": "true"},
                timeout=6,
            )
            if res.status_code == 200:
                QMessageBox.information(self, "Success", "Connected to Friday backend successfully!")
            elif res.status_code == 401:
                QMessageBox.warning(self, "Auth Error", "Connected to server, but the API key was rejected (HTTP 401).")
            else:
                QMessageBox.warning(self, "Status", f"Server responded with code {res.status_code}.")
        except Exception as exc:
            QMessageBox.critical(self, "Connection Failed", f"Could not reach Friday backend:\n{exc}")
        finally:
            self.test_ai_btn.setEnabled(True)
            self.test_ai_btn.setText("Ping Friday Server")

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
            "AI_ENDPOINT_URL": self.endpoint_input.text().strip().rstrip("/"),
            "FRIDAY_API_KEY": self.api_key_input.text().strip(),
            "GROQ_ENABLED": "true" if self.groq_enabled.isChecked() else "false",
            "GROQ_API_KEY": self.groq_key_input.text().strip(),
            "GROQ_MODEL": self.groq_model_input.text().strip() or "llama-3.3-70b-versatile",
            "GEMINI_API_KEY": self.gemini_key_input.text().strip(),
            "OPENWEATHER_API_KEY": self.weather_key_input.text().strip(),
            "DEFAULT_CITY": self.city_input.text().strip() or "Nagpur",
            "TELEGRAM_BOT_TOKEN": token,
            "TELEGRAM_ALLOWED_USER_IDS": allowed_ids,
            "TELEGRAM_WHISPER_MODEL": self.telegram_model_input.text().strip() or "base",
            "TELEGRAM_VOICE_LANGUAGE": language,
            "TELEGRAM_ENABLED": "true" if self.telegram_enabled.isChecked() else "false",
        }

        # Quote values and replace atomically so tokens never become malformed
        # environment entries, and failed writes don't silently appear successful.
        env_path = Path(__file__).resolve().parents[1] / ".env"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".env.", suffix=".tmp",
                                             dir=env_path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                if env_path.is_file():
                    handle.write(env_path.read_text(encoding="utf-8"))
            for key, value in settings_map.items():
                set_key(str(temporary), key, value, quote_mode="always")
            os.replace(temporary, env_path)
        except Exception:
            QMessageBox.warning(self, "Save failed", "Could not save .env. Check folder permissions; settings have not been applied.")
            return
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
        bool_keys = {"TELEGRAM_ENABLED", "GROQ_ENABLED"}
        for key, value in settings_map.items():
            setattr(config, key, value == "true" if key in bool_keys else value)
        self.accept()

    def _apply_dialog_styles(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #0d0c0f;
                color: #faf7f2;
                font-family: 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #d6d3d1;
                font-size: 12px;
                font-weight: 500;
            }
            QCheckBox {
                color: #e7e5e4;
                font-size: 12px;
                spacing: 8px;
            }
            QLineEdit {
                background-color: #17151a;
                color: #faf7f2;
                border: 1px solid #2e2932;
                border-radius: 8px;
                padding: 8px 12px;
                font-size: 13px;
            }
            QLineEdit:focus {
                border-color: #f59e0b;
            }
            QTabWidget::pane {
                border: 1px solid #292524;
                background: #141217;
                border-radius: 10px;
                top: -1px;
            }
            QTabBar::tab {
                background: #17151a;
                color: #a8a29e;
                padding: 8px 16px;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background: #141217;
                color: #f59e0b;
                border-bottom: 2px solid #f59e0b;
            }
            QPushButton {
                background: #1f1c24;
                color: #f5f5f4;
                border: 1px solid #332e38;
                border-radius: 8px;
                padding: 8px 14px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover {
                background: #2b2730;
                color: #ffffff;
            }
            QPushButton#dialogPrimaryBtn {
                background: #f59e0b;
                color: #0d0c0f;
                font-weight: 800;
                border: none;
            }
            QPushButton#dialogPrimaryBtn:hover {
                background: #fbbf24;
            }
            QPushButton#dialogSecondaryBtn {
                background: transparent;
                border: 1px solid #332e38;
                color: #a8a29e;
            }
            QPushButton#dialogSecondaryBtn:hover {
                background: #1f1c24;
                color: #faf7f2;
            }
        """)
