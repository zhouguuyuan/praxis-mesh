"""极简 YAML frontmatter 解析：只支持本仓指令文件实际用到的形态。

⛔ 不引入通用 YAML 解析 frontmatter 的复杂度：这里只认
`key: value`、`key:` + `  - item` 列表、以及 `key: >`/`|` 折叠块；
其它形态如实报 `UNSUPPORTED`，⛔ 不静默忽略。
"""
from __future__ import annotations

import os

MAX_BYTES = 512 * 1024


def parse(text: str) -> tuple[dict, str, str]:
    """返回 `(frontmatter, body, problem)`；`problem` 非空表示 frontmatter 不可用。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text, "NO_FRONTMATTER"
    try:
        closing = next(index for index, line in enumerate(lines[1:], 1)
                       if line.strip() == "---")
    except StopIteration:
        return {}, text, "UNCLOSED_FRONTMATTER"
    fields: dict = {}
    current_key = ""
    index = 1
    while index < closing:
        line = lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and current_key:
            value = stripped[2:].strip().strip('"').strip("'")
            if not isinstance(fields.get(current_key), list):
                fields[current_key] = []
            fields[current_key].append(value)
            continue
        if ":" not in line:
            return {}, text, f"UNSUPPORTED_LINE:{stripped[:40]}"
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not key:
            return {}, text, "EMPTY_KEY"
        current_key = key
        if value in (">", "|"):
            block = []
            while index < closing and (not lines[index].strip()
                                       or lines[index].startswith((" ", "\t"))):
                block.append(lines[index].strip())
                index += 1
            fields[key] = " ".join(part for part in block if part) if value == ">" \
                else "\n".join(block).strip()
        elif value == "":
            fields[key] = ""
        else:
            fields[key] = value.strip('"').strip("'")
    body = "\n".join(lines[closing + 1:])
    return fields, body, ""


def parse_file(path: str) -> tuple[dict, str, str]:
    if os.path.getsize(path) > MAX_BYTES:
        return {}, "", "TOO_LARGE"
    try:
        with open(path, encoding="utf-8") as handle:
            return parse(handle.read())
    except (OSError, UnicodeError) as exc:
        return {}, "", f"UNREADABLE:{type(exc).__name__}"
