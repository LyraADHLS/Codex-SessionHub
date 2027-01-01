"""Small, display-only Markdown subset shared by the orb and the board.

No input is interpreted as HTML, RTF or a destination. A link run can only
refer to a previously parsed and validated reference by its index.
"""
from bisect import bisect_right
import re
import unicodedata


_TOKEN = re.compile(r"\x00([0-9]+)\x00")
_INLINE = re.compile(r"\x00([0-9]+)\x00|`([^`\n\x00]+)`|\*\*")
_LIST = re.compile(r"^([ \t]{0,12})([-+*•]|\d{1,3}[.)])[ \t]+(.+)$")
_HEAD = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+)$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^`~]*)$")
_RULE = re.compile(r"^ {0,3}(?:-{3,}|\*{3,}|_{3,})[ \t]*$")
_COL = re.compile(r"^:?-{2,}:?$")
_CELL = re.compile(r"(?<!\\)\|")
_LIMIT = 320


def _protected(raw, indexed, offset=0):
    """Exchange only trusted UTF-16 spans for non-forgeable local placeholders."""
    out, last = [], 0
    for i, ref in indexed:
        a, b = (ref["start"] - offset) * 2, (ref["end"] - offset) * 2
        if last <= a < b <= len(raw):
            out.append(raw[last:a].decode("utf-16-le", "replace").replace("\0", "�"))
            out.append(f"\0{i}\0")
            last = b
    out.append(raw[last:].decode("utf-16-le", "replace").replace("\0", "�"))
    return "".join(out).replace("\r\n", "\n").replace("\r", "\n")


def _runs(line, mode="text"):
    # Never parse formatting recursively inside code or a link caption.
    # Track paired delimiters in one pass, including for very long unclosed spans.
    pos, result, opening = 0, [], None
    pattern = _INLINE if mode == "text" else _TOKEN
    for match in pattern.finditer(line):
        if pos < match.start():
            result.append((mode, line[pos:match.start()]))
        if match[1] is not None:
            result.append(("link", int(match[1])))
        elif match[2] is not None:
            result.append(("code", match[2]))
        elif (opening is not None and len(result) > opening + 1
              and not line[match.start() - 1].isspace()):
            inner = result[opening + 1:]
            result[opening:] = [("strong" if k == "text" else k, v) for k, v in inner]
            opening = None
        else:
            if opening is None and match.end() < len(line) and not line[match.end()].isspace():
                opening = len(result)
            result.append((mode, "**"))
        pos = match.end()
    if pos < len(line):
        result.append((mode, line[pos:]))
    return result


def _cells(line):
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|")):
        return []
    return [part.strip().replace(r"\|", "|") for part in _CELL.split(s[1:-1])]


def _blocks(text):
    lines = text.split("\n")
    i, gap, fence = 0, 0, ""
    while i < len(lines):
        line = lines[i]
        i += 1
        if fence:
            if line.strip().startswith(fence) and not line.strip()[len(fence):].strip(fence[0]):
                fence, gap = "", 8
            else:
                yield "pre", gap, _runs(line, "literal")
                gap = 0
            continue
        if not line.strip():
            gap = 9
            continue
        if m := _FENCE.fullmatch(line):
            fence = m[1]
            if m[2].strip():
                yield "language", max(6, gap), _runs(m[2].strip(), "literal")
                gap = 1
            else:
                gap = max(6, gap)
            continue
        elif m := _HEAD.fullmatch(line):
            yield "title" if len(m[1]) <= 2 else "heading", max(gap, 9), _runs(m[2].strip())
        elif m := _LIST.fullmatch(line):
            marker = m[2] if m[2][0].isdigit() else "•"
            tabs = min(3, len(m[1].expandtabs(2)) // 2)
            yield "list", max(2, gap), [("marker", "  " * tabs + marker), *_runs(m[3])]
        elif line.startswith("> "):
            yield "quote", max(3, gap), _runs(line[2:])
        elif _RULE.fullmatch(line):
            yield "rule", 5, [("literal", "───────")]
        elif (i < len(lines) and line.lstrip().startswith("|")
              and 2 <= len(cells := _cells(line)) <= 12
              and len(div := _cells(lines[i])) == len(cells)
              and all(_COL.fullmatch(v) for v in div)):
            rows = [[_runs(v) for v in cells]]
            i += 1
            while i < len(lines) and len(values := _cells(lines[i])) == len(cells):
                rows.append([_runs(v) for v in values])
                i += 1
            yield "table", max(6, gap), rows
            gap = 7
            continue
        else:
            runs = _runs(line)
            alone = len(runs) == 1 and runs[0][0] == "strong" and len(runs[0][1]) < 45
            yield "heading" if alone else "p", gap, runs
        gap = 0


def excerpt(text):
    """Single-line notification preview. Never alter the stored message."""
    plain = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*(?:\)|$)", r"\1", text[:1024])
    lines = []
    for kind, _, runs in _blocks(plain.replace("\0", "�")):
        if kind in ("language", "rule"):
            continue
        if kind == "table":
            lines.append(" / ".join("".join(v for _, v in cell) for cell in runs[0]))
        else:
            lines.append("".join(v for k, v in runs if k != "marker"))
    return " · ".join(" ".join(line.split()) for line in lines if line.strip())


def board(text, refs):
    """Return structured runs only for reasonably sized, explicitly opened replies."""
    if not text or len(text) > 64000 or text.count("\n") > 1200 or len(refs) > 1024:
        return None
    protected = _protected(text.encode("utf-16-le", "surrogatepass"), enumerate(refs))
    return list(_blocks(protected))


def units(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _em(text):
    return sum(1 if unicodedata.east_asian_width(c) in ("W", "F") else
               .38 if c.isspace() else .67 for c in text)


def _table(rows, gap, refs):
    """Compact tables use tab stops. Wide tables keep their cell order with visible separators."""
    def label(cell):
        return "".join(refs[v]["label"] if k == "link" else v for k, v in cell)
    widths = [max(_em(label(cell)) for cell in col) for col in zip(*rows)]
    if sum(widths) + (len(widths)-1) * 1.15 <= 17.4:
        tabs, x = [], 0
        for width in widths[:-1]:
            x += width + 1.15
            tabs.append(x)
        for n, row in enumerate(rows):
            runs = []
            for i, cell in enumerate(row):
                if i:
                    runs.append(("text", "\t"))
                runs.extend(cell)
            yield "headrow" if not n else "row", gap if not n else 3, runs, tuple(tabs)
    else:
        # Preserve every header and data link, without multiplying long captions.
        for n, row in enumerate(rows):
            runs = []
            for i, cell in enumerate(row):
                if i:
                    runs.append(("separator", "   ·   "))
                runs.extend(cell)
            yield "headrow" if not n else "row", gap if not n else 5, runs, ()


def clause_breaks(text):
    """Suggest two-line breaks for short full-width prose; retain native copy offsets."""
    result, pos = {}, 0
    for line in text.replace("\r\n", "\n").split("\n"):
        value = line.removeprefix("•\t")
        if (16 <= len(value) <= 72 and any(c in "。！？；，" for c in value[:-1])
                and all(unicodedata.east_asian_width(c) in ("W", "F") for c in value)):
            # Prefer a sentence end to a comma if both parts fit in two lines.
            possible = [i for i, c in enumerate(value, 1)
                        if c in "。！？；，" and len(value)/2 <= i <= len(value)*.78]
            if possible:
                split = min(possible, key=lambda n: n + (3 if value[n-1] in "，；" else 0))
                indent = 1.18 if line != value else 0
                result[pos] = len(value) + indent, split + indent
                if len(result) == 64:
                    break
        pos += units(line) + 1
    return result


def focus_index(parts, message):
    """Locate the clicked public message without matching an echo in a prompt."""
    if not message:
        return None
    for index in range(len(parts) - 1, -1, -1):
        label, _, body = parts[index][0].partition("\n")
        if label in ("Codex", "进度") and (body == message or
                (message.endswith("…") and len(message) > 1 and body.startswith(message[:-1]))):
            return index
    return None


def orb(text, refs, sections, *, standalone=False):
    """Flatten styled blocks with exact RichEdit character ranges, including emoji."""
    raw = text.encode("utf-16-le", "surrogatepass")
    out, targets, styles, paragraphs = [], [], [], []
    pos, index, previous_para = 0, 0, None

    def add(value, style=""):
        nonlocal pos
        if not value:
            return
        out.append(value)
        start = pos
        pos += units(value)
        if style:
            # A block of code needs one RichEdit operation, not one per line.
            if styles and styles[-1][2] == style and (
                    styles[-1][1] == start or (styles[-1][1] + 1 == start and out[-2] == "\n")):
                start = styles.pop()[0]
            styles.append((start, pos, style))

    def render(kind, gap, runs, tabs=()):
        nonlocal previous_para
        if out:
            add("\n")
        start = pos
        left, hanging = 0, 0
        if kind == "list":
            token = runs[0][1]
            prefix = token.lstrip()
            left = (len(token)-len(prefix)) * .62
            hanging = max(1.18, _em(prefix) + .48)
            tabs = (left + hanging,)
        elif kind in ("quote", "pre", "language"):
            left = .85
        para = (gap if start else 0, left, hanging, tabs, kind)
        if tabs or left or gap or kind in ("title", "heading"):
            # A range ending at the first character of a paragraph excludes it.
            # Include one character of the last paragraph in a repeated group.
            if previous_para == para and runs:
                paragraphs[-1] = (*paragraphs[-1][:-1], start + 1)
            else:
                paragraphs.append((start, *para, start))
        previous_para = para
        for style, value in runs:
            if style == "link":
                ref = refs[value]
                if kind == "resources":
                    if pos != start:
                        add("　 ")
                    add("📄" if ref["kind"] == "file" else "🌐", "symbol")
                    add("\u00a0")
                if targets and targets[-1]["end"] == pos:
                    add("\u2009")
                first = pos
                add(ref["label"])
                targets.append(dict(ref, start=first, end=pos))
                if kind == "resources" and ref["kind"] == "web":
                    add("\u00a0")
                    add("↗", "symbol")
            elif style == "marker":
                add(value.lstrip() + "\t", "marker")
            elif style in ("text", "literal") or (style == "strong" and kind in ("heading", "title")):
                add(value, "" if kind in ("p", "list", "row") else kind)
            else:
                add(value, style)

    marks = list(sections)
    if not marks or marks[0][0]:
        marks.insert(0, (0, False))
    for n, (a, known) in enumerate(marks):
        b = marks[n + 1][0] if n + 1 < len(marks) else len(raw) // 2
        first = index
        while index < len(refs) and refs[index]["start"] < b:
            index += 1
        content = _protected(raw[2*a:2*b], ((j, refs[j]) for j in range(first, index)), a)
        content = content.strip("\n")
        name, split, body = content.partition("\n")
        role = {"你":"user", "Codex":"assistant", "进度":"progress"}.get(name)
        if name.startswith("提醒 · "):
            role = "notice"
        if not known or not split or not role:
            render("plain", 6, _runs(content, "literal"))
            continue
        if not standalone or role == "user":
            render(role, 14, [("literal", name)])
        if role == "user":
            render("plain", 2, _runs(body, "literal"))
            continue
        first_line = True
        for kind, gap, runs in _blocks(body):
            if first_line:
                first_line, gap = False, 2
            elif standalone:
                if kind in ("heading", "title"):
                    gap = max(15, gap)
                elif kind == "list":
                    gap = max(7, gap)
                elif kind == "p" and any(k == "link" for k, _ in runs) and all(
                        k == "link" or (k == "text" and not v.strip()) for k, v in runs):
                    kind, gap = "resources", 34
                    runs = [(k, v) for k, v in runs if k == "link"]
            if kind == "table":
                for row in _table(runs, gap, refs):
                    render(*row)
            else:
                if role == "progress" and kind == "p":
                    kind = "update"
                render(kind, gap, runs)
    # Thousands of individual EM_SETCHARFORMAT calls would block the UI. Drop
    # decorative detail first, keeping all text and independently issued links.
    if len(styles) > _LIMIT:
        important = {"user", "assistant", "progress", "notice", "heading", "title", "headrow"}
        styles = [run for run in styles if run[2] in important]
    return "".join(out), targets, (styles[-_LIMIT:], paragraphs[-_LIMIT:])


def localize_labels(text, refs, styles, language):
    """Relabel only tagged UI headings. RichEdit and link spans use UTF-16 offsets."""
    if not styles or language.locale == "zh-CN":
        return text, refs, styles
    raw = text.encode("utf-16-le", "surrogatepass")
    runs, paragraphs = styles
    chunks, ends, offsets = [], [], [0]
    last = 0
    for a, b, kind in runs:
        if kind not in ("user", "progress", "notice"):
            continue
        label = raw[2*a:2*b].decode("utf-16-le", "surrogatepass")
        if kind == "notice" and label.startswith("提醒 · "):
            value = language("提醒 · {kind}", kind=language(label[5:]))
        elif label in ("你", "进度", "你 · 已入队"):
            value = language(label)
        else:
            continue
        chunks.extend((raw[2*last:2*a], value.encode("utf-16-le")))
        ends.append(b)
        offsets.append(offsets[-1] + units(value) - (b-a))
        last = b
    if not ends:
        return text, refs, styles
    chunks.append(raw[2*last:])

    def shifted(pos):
        return pos + offsets[bisect_right(ends, pos)]

    links = [dict(r, start=shifted(r["start"]), end=shifted(r["end"])) for r in refs]
    ranges = [(shifted(a), shifted(b), kind) for a, b, kind in runs]
    blocks = [(shifted(a), gap, left, hanging, tabs, kind, *map(shifted, end))
              for a, gap, left, hanging, tabs, kind, *end in paragraphs]
    return b"".join(chunks).decode("utf-16-le", "surrogatepass"), links, (ranges, blocks)
