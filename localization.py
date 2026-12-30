"""Local interface language. Never translate conversations, URLs or user data."""
import ctypes
import json
import os
from dataclasses import dataclass
from pathlib import Path

MODES = ("auto", "zh-CN", "en")
EN = json.loads((Path(__file__).resolve().parent / "web" / "en.json").read_text(encoding="utf-8"))


def windows_locale():
    """Use the current user's Windows display language, not the keyboard or region."""
    try:
        language = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return "zh-CN" if (language & 0x3ff) == 4 else "en"
    except (AttributeError, OSError):
        return "zh-CN"


@dataclass(frozen=True)
class Language:
    mode: str = "auto"
    locale: str = "zh-CN"

    @classmethod
    def resolve(cls, mode):
        if mode not in MODES:
            raise ValueError("请选择界面语言。")
        return cls(mode, windows_locale() if mode == "auto" else mode)

    @classmethod
    def read(cls, folder):
        try:
            return cls.resolve((Path(folder) / "language.txt").read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            return cls.resolve("auto")

    def save(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "language.txt"
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(self.mode, encoding="ascii")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def __call__(self, source, **values):
        text = EN.get(source, source) if self.locale == "en" else source
        return text.format(**values) if values else text

    def feedback(self, text):
        """Format the three shortcut diagnostics that carry key combinations."""
        if self.locale == "en" and isinstance(text, str):
            for suffix in (" 已被另一个对话或功能使用。", " 已被其他程序占用，请换一个组合。原设置保留。"):
                if text.endswith(suffix):
                    return self("{key}" + suffix, key=text[:-len(suffix)])
            if text.startswith("全局键 ") and text.endswith(" 已被占用，请重新设置。"):
                keys = text.removeprefix("全局键 ").removesuffix(" 已被占用，请重新设置。")
                return self("全局键 {keys} 已被占用，请重新设置。", keys=keys.replace("、", ", "))
        return self(text) if isinstance(text, str) else text

    def info(self):
        return {"mode": self.mode, "locale": self.locale}


DEFAULT = Language()
