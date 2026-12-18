"""Line-preserving TOML editing helpers for user-owned config.toml."""


def toml_string(value: str) -> str:
    if any(ord(c) < 32 for c in value):
        raise ValueError("value may not contain control characters or newlines")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def split_comment(line: str) -> str:
    """Trailing ` # comment` of an assignment line (outside quotes), or ''."""
    in_double = False
    in_single = False
    i = 0
    while i < len(line):
        c = line[i]
        if c == "\\" and in_double:
            i += 2
            continue
        if c == '"' and not in_single:
            in_double = not in_double
        elif c == "'" and not in_double:
            in_single = not in_single
        elif c == "#" and not in_double and not in_single and i > 0 and line[i - 1] in " \t":
            return "  " + line[i:]
        i += 1
    return ""


def _strip_inline_comment(line: str) -> str:
    """Return line with any trailing `# comment` outside quotes removed."""
    in_double = False
    in_single = False
    i = 0
    while i < len(line):
        c = line[i]
        if c == "\\" and in_double:
            i += 2
            continue
        if c == '"' and not in_single:
            in_double = not in_double
        elif c == "'" and not in_double:
            in_single = not in_single
        elif c == "#" and not in_double and not in_single:
            return line[:i].strip()
        i += 1
    return line.strip()


def line_key(line: str) -> str | None:
    """Return the unquoted key on an assignment line, or None."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    raw_key = stripped.split("=", 1)[0].strip()
    if len(raw_key) >= 2 and raw_key[0] == raw_key[-1] and raw_key[0] in ('"', "'"):
        return raw_key[1:-1]
    return raw_key


def assign(lines: list[str], start: int, end: int, key: str, rendered: str) -> None:
    """Set key = rendered within lines[start:end], preserving an inline comment."""
    new_line = f"{key} = {rendered}"
    for i in range(start, end):
        if line_key(lines[i]) == key:
            lines[i] = new_line + split_comment(lines[i])
            return
    insert_at = end
    while insert_at > start and not lines[insert_at - 1].strip():
        insert_at -= 1
    lines.insert(insert_at, new_line)


def remove_key(lines: list[str], start: int, end: int, key: str) -> None:
    for i in range(start, end):
        if line_key(lines[i]) == key:
            del lines[i]
            return


def table_range(lines: list[str], header: str) -> tuple[int, int] | None:
    starts = [i for i, line in enumerate(lines) if _strip_inline_comment(line) == header]
    if not starts:
        return None
    start = starts[0]
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")),
        len(lines),
    )
    return start, end


def top_level_end(lines: list[str]) -> int:
    return next(
        (i for i, line in enumerate(lines) if line.lstrip().startswith("[")),
        len(lines),
    )
