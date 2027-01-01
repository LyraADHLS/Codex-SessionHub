"""Turn visible text into clickable references. No lookups or network on render."""

import hashlib
import hmac
import itertools
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import subprocess
from urllib.parse import quote, unquote, urlsplit


class LinkError(ValueError):
    pass


PREVIEW_LIMIT = 65536
ORB_LIMIT = 24000
ORB_KINDS = ("web", "file")


# In particular, do not interpret shell: commands, network shares or device names.
_DRIVE = re.compile(r"^[a-zA-Z]:[\\/]")
_CONTROL = re.compile(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]')
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_FENCE = re.compile(r"^[ \t]{0,3}(?:\x60{3,}|~{3,}).*$", re.M)
_START = re.compile(
    r"(?P<fence>" + _FENCE.pattern + r")|"
    r"(?P<code>\x60[^\x60\n]{1,8192}\x60)|"
    r"(?P<md>!?\[(?P<caption>[^\]\n]{0,768})\]\()|"
    r"(?P<auto>(?<![a-zA-Z0-9_:/\\])(?:https?://|codex://threads/|file:///|/?[a-z]:[\\/])"
    r"""[^\s<>"'\x60\[\]，。；！？、【】《》（）]{1,8192})""", re.I | re.M)
_LOCATION = re.compile(r"(?:#L\d+(?:C\d+)?(?:-L?\d+)?|:\d+(?::\d+)?)$", re.I)
_SECTION = re.compile(r"(?i)(?<=\.html)#|(?<=\.htm)#|(?<=\.pdf)#")
_THREAD = re.compile(r"codex://threads/([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", re.I)
_DOCUMENTS = frozenset(
    ".pdf .txt .md .csv .tsv .xlsx .docx .pptx .ods .odt .odp .rtf .png .jpg .jpeg .bmp "
    ".gif .webp .avif .tif .tiff .ico .mp4 .mov .webm .mkv .avi .m4v .mp3 .wav .ogg .flac "
    ".m4a .html .htm .zip .7z .rar .epub .heic".split())
_TEXT = frozenset(
    ".py .pyw .js .cjs .mjs .jsx .ts .tsx .cpp .cc .c .h .hpp .cs .java .rs .swift "
    ".go .kt .vue .sql .css .json .jsonl .yml .yaml .toml .xml .ini .cfg .log .tex "
    ".srt .vtt .mdx .rst .ps1 .sh .bat .cmd .r .lua .svg .ipynb .dart .rb .php".split())


def split_section(target):
    if section := _SECTION.search(target):
        return target[:section.start()], target[section.end():]
    return target, ""


def _local(raw, cwd):
    value, section = split_section(raw.strip())
    if not section:
        value = _LOCATION.sub("", value)
    if value.lower().startswith("file:///"):
        value = value[7:]
    value = unquote(value, errors="strict")
    if value.startswith("/") and _DRIVE.match(value[1:]):
        value = value[1:]
    if (not value or _CONTROL.search(value) or any(c in value for c in '"<>|*?')
            or value.startswith(("/", "\\"))):
        return ""
    relative = not _DRIVE.match(value)
    if relative:
        if (_SCHEME.match(value) or not _DRIVE.match(cwd)
                or not (PureWindowsPath(value).suffix or "\\" in value or "/" in value)):
            return ""
        value = ntpath.join(cwd, value)
    if ":" in value[2:]:
        return ""
    path = ntpath.normpath(value)
    if relative and not PureWindowsPath(path).is_relative_to(PureWindowsPath(cwd)):
        return ""
    for part in PureWindowsPath(path).parts[1:]:
        if (part.rstrip(" .") != part or
                re.fullmatch(r"(?i)(?:con|prn|nul|aux|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)",
                             part.partition(".")[0].strip())):
            return ""
    return path + ("#" + section if section else "")


def destination(value, cwd=""):
    value = value.strip()
    if not value or len(value) > 8192 or _CONTROL.search(value):
        return None
    try:
        if value.lower().startswith(("https://", "http://")):
            net = urlsplit(value)
            if (not net.hostname or "@" in net.netloc or any(c in value for c in '\\<>"')
                    or any(ch.isspace() for ch in net.netloc)):
                return None
            _ = net.port
            return "web", value.replace(" ", "%20")
        if (thread := _THREAD.fullmatch(value)):
            return "thread", thread[1].lower()
        path = _local(value, cwd)
        if path:
            return "file", path
    except (UnicodeError, ValueError):
        pass
    return None


def _markdown(text, start):
    # Balanced parentheses are common in generated file names and Wikipedia URLs.
    depth = 1
    for j in range(start, min(len(text), start + 8193)):
        ch = text[j]
        if ch in "\n\r":
            return
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if not depth:
                raw = text[start:j].strip()
                raw = re.sub(r"""\s+(?:"[^"]*"|'[^']*')$""", "", raw)
                if raw.startswith("<") and raw.endswith(">"):
                    raw = raw[1:-1]
                return j + 1, raw


def references(text, cwd="", *, clipped=False, visible_start=0):
    """UTF-16 offsets relative to text[visible_start:], as used by JS and RichEdit."""
    if not text or not any(c in text for c in ("[", ":", "\x60")):
        return
    # Look behind at most one whole Markdown link (768 + 8192 plus delimiters)
    # to distinguish a cut-off URL from a complete link later on the same line.
    cursor = max(0, visible_start - 9000)
    prev, offset = visible_start, 0
    fence = ""
    if cursor:
        for m in _FENCE.finditer(text, 0, cursor):
            c = m[0].lstrip()[0]
            if not fence or c == fence:
                fence = "" if fence else c
    while (match := _START.search(text, cursor)):
        start, cursor = match.span()
        if match["fence"]:
            c = match[0].lstrip()[0]
            if not fence or c == fence:
                fence = "" if fence else c
            continue
        if fence:
            continue
        if match["md"]:
            pair = _markdown(text, cursor)
            if not pair:
                if clipped and "\n" not in text[cursor:]:
                    break
                continue
            cursor, raw = pair
            caption = match["caption"].strip().strip("\x60") or raw
        elif match["code"]:
            raw = caption = match[0][1:-1]
            if not re.match(r"(?i)(?:/?[a-z]:[\\/]|file:///|https?://|codex://threads/)", raw):
                continue
        else:
            if clipped and cursor == len(text):
                continue
            raw = match[0].rstrip(".,;:!?*")
            if raw.endswith(")"):
                raw = raw[:len(raw) - min(len(raw) - len(raw.rstrip(")")),
                                         max(0, raw.count(")") - raw.count("(")))]
            cursor = start + len(raw)
            caption = raw
        if start < visible_start:
            continue
        found = destination(raw, cwd)
        if not found:
            continue
        kind, target = found
        offset += len(text[prev:start].encode("utf-16-le", "surrogatepass")) // 2
        end = offset + len(text[start:cursor].encode("utf-16-le", "surrogatepass")) // 2
        yield dict(start=offset, end=end, label=caption, kind=kind, target=target)
        prev, offset = cursor, end


def after_preview(text, cwd, limit):
    """Keep the card small without losing files beyond the visible excerpt."""
    if len(text) <= limit:
        return []
    boundary = len(text[:limit].encode("utf-16-le", "surrogatepass")) // 2
    refs = references(text[:PREVIEW_LIMIT], cwd, clipped=len(text) > PREVIEW_LIMIT)
    return list(itertools.islice((ref for ref in refs if ref["end"] > boundary), 12))


def has_orb_link(text, cwd):
    """Check the dashboard preview and the orb's visible tail without opening targets."""
    cut = len(text) > PREVIEW_LIMIT
    if any(ref["kind"] in ORB_KINDS for ref in references(text[:PREVIEW_LIMIT], cwd, clipped=cut)):
        return True
    return cut and any(ref["kind"] in ORB_KINDS
                       for ref in references(text, cwd, visible_start=len(text) - ORB_LIMIT))


def orb_text(parts, cwd, limit=ORB_LIMIT, *, sections=None, translate=str):
    """Return plain labels and matching RichEdit ranges for the visible tail only.

    Offsets here and in references() count UTF-16 units. RichEdit stores one
    character per paragraph, even when WM_SETTEXT receives CRLF.
    """
    parts = [(s.replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd"), cut)
             for s, cut in parts]
    skip = sum(len(s) for s, _ in parts) + max(0, len(parts) - 1) * 2 - limit
    clipped = skip > 0
    out = bytearray()
    refs = []

    def append(s):
        out.extend(s.encode("utf-16-le", "surrogatepass"))

    if clipped:
        append(translate("较长内容已省略，请到原会话查看。") + "\n\n")
    for i, (part, cut) in enumerate(parts):
        if i:
            append("\n\n"[max(skip, 0):])
            skip -= 2
        if skip >= len(part):
            skip -= len(part)
            continue
        start = max(0, skip)
        skip = 0
        if sections is not None:
            sections.append((len(out) // 2, start == 0))
        raw = part[start:].encode("utf-16-le", "surrogatepass")
        pos = 0
        for ref in references(part, cwd, clipped=cut, visible_start=start):
            if ref["kind"] not in ORB_KINDS:
                continue
            out.extend(raw[pos:ref["start"] * 2])
            # Adjacent CFE_LINK runs would otherwise merge into one EN_LINK.
            if refs and refs[-1]["end"] == len(out) // 2:
                append("\u2009")
            pos = ref["end"] * 2
            ref["start"] = len(out) // 2
            append(ref["label"])
            ref["end"] = len(out) // 2
            refs.append(ref)
        out.extend(raw[pos:])
    return out.decode("utf-16-le", "replace"), refs, clipped


class LinkPass:
    """A page may open only targets issued from this account's displayed messages."""

    def __init__(self):
        self._key = secrets.token_bytes(32)

    def _ticket(self, owner, tid, path):
        data = "\0".join((owner, tid, path)).encode("utf-8")
        return hmac.new(self._key, data, hashlib.sha256).hexdigest()

    def collect(self, text, row, owner, *, clipped=False):
        result = list(references(text, row.get("cwd", ""), clipped=clipped))
        return self.authorize(result, row, owner)

    def authorize(self, result, row, owner, *, native=False):
        for ref in result:
            if native or ref["kind"] == "file":
                ref["ticket"] = self._ticket(owner, row["id"], ref["target"])
        return result

    def validate(self, owner, tid, path, ticket):
        if not (isinstance(path, str) and isinstance(ticket, str)
                and len(path) <= 32760 and ticket.isascii() and len(ticket) == 64
                and hmac.compare_digest(ticket, self._ticket(owner, tid, path))):
            raise LinkError("链接已过期，请刷新后再打开。")


def _check_disk(path):
    import ctypes
    if not _DRIVE.match(path) or ctypes.windll.kernel32.GetDriveTypeW(path[:3]) not in (2, 3, 5, 6):
        raise LinkError("仅支持本机磁盘上的文件。")


def open_file(target, reveal=False):
    """Never execute raw commands or pass link text to a shell."""
    try:
        target, section = split_section(target)
        _check_disk(target)
        path = Path(target).resolve(strict=True)
        _check_disk(str(path))
        if path.is_dir():
            os.startfile(str(path), "explore")
            return "已请求打开文件夹"
        if not path.is_file():
            raise LinkError("未找到可打开的本地文件。")
        ext = path.suffix.lower()
        system = Path(os.environ["SystemRoot"])
        if reveal or ext not in _DOCUMENTS | _TEXT:
            subprocess.Popen([str(system / "explorer.exe"), "/select,", str(path)])
            return "已在文件夹中定位，未运行文件"
        if ext in _TEXT:
            subprocess.Popen([str(system / "System32/notepad.exe"), str(path)])
            return "已请求以文本方式查看"
        if section and ext in (".html", ".htm", ".pdf"):
            uri = path.as_uri() + "#" + quote(section, safe="=,;?:.@&/+-%")
            for name, browser in (("ProgramFiles(x86)", "Microsoft/Edge/Application/msedge.exe"),
                                  ("ProgramFiles", "Google/Chrome/Application/chrome.exe")):
                if os.environ.get(name) and (exe := Path(os.environ[name]) / browser).is_file():
                    subprocess.Popen([str(exe), uri])
                    return "已请求打开指定位置"
            os.startfile(uri, "open")
        else:
            try:
                os.startfile(str(path), "open")
            except OSError:
                if ext not in (".md", ".txt", ".csv", ".tsv"):
                    raise
                subprocess.Popen([str(system / "System32/notepad.exe"), str(path)])
                return "已请求以文本方式查看"
        return "已请求打开文件"
    except FileNotFoundError:
        raise LinkError("文件可能已移动或删除，请核对路径。") from None
    except (OSError, RuntimeError):
        raise LinkError("Windows 未能打开，请查看所在文件夹或复制路径。") from None
