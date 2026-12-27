"""Attribute GitLab diff hunks to the author of their pre-change lines."""

import dataclasses
import os
import re
import subprocess
from pathlib import Path


def _git(repo, *args, errors="replace"):
    result = subprocess.run(
        ["git", "-C", repo, "--literal-pathspecs", *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True, timeout=45,
    )
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip()[:240] or "git 读取失败")
    return result.stdout.decode(errors=errors)


@dataclasses.dataclass
class Hunk:
    text: str
    removed: set[int] = dataclasses.field(default_factory=set)
    added: list[tuple[int, str]] = dataclasses.field(default_factory=list)


_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*$", re.M)
_SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")


def _hunks(diff, lines):
    headers = list(_HEADER.finditer(diff))
    if not headers:
        raise ValueError("没有可解析的文本 diff，可能是二进制或被截断")
    for i, match in enumerate(headers):
        old, old_count, _, new_count = match.groups()
        old_count, new_count = int(old_count or 1), int(new_count or 1)
        cursor = int(old) - bool(old_count)
        if not 0 <= cursor <= len(lines):
            raise ValueError("变更位置超出基线文件范围")
        end = headers[i + 1].start() if i + 1 < len(headers) else len(diff)
        hunk = Hunk(diff[match.start():end].rstrip("\n"))
        for row in hunk.text.split("\n")[1:]:
            if row.startswith("\\ "):
                continue
            if not row or row[0] not in " +-":
                raise ValueError("diff 行格式异常")
            if row[0] == "+":
                hunk.added.append((cursor, row[1:]))
            else:
                if cursor >= len(lines) or lines[cursor].rstrip("\r") != row[1:].rstrip("\r"):
                    raise ValueError(f"旧行 {cursor + 1} 与基线不符")
                cursor += 1
                old_count -= 1
                if row[0] == "-":
                    hunk.removed.add(cursor)
            if row[0] != "-":
                new_count -= 1
        if old_count or new_count or not (hunk.removed or hunk.added):
            raise ValueError("diff 行数不符或内容被截断")
        yield hunk


@dataclasses.dataclass(frozen=True)
class Scope:
    name: str
    start: int
    end: int
    indent: int | None = None

    def touches(self, hunk):
        if any(self.start <= n <= self.end for n in hunk.removed):
            return True
        for n, code in hunk.added:
            if not code.strip():
                continue
            if self.indent is None:
                if self.start <= n < self.end:
                    return True
            elif self.start <= n <= self.end:
                return len(code) - len(code.lstrip()) > self.indent
        return False


def _scopes(path, lines):
    if path.endswith(".py"):
        pending = []
        for i, row in enumerate(lines, 1):
            if not row.strip() or row.lstrip().startswith("#"):
                continue
            indent = len(row) - len(row.lstrip())
            while pending and indent <= pending[-1][2]:
                name, start, depth = pending.pop()
                yield Scope(name, start, i - 1, depth)
            match = re.match(r"\s*(?:async\s+)?def\s+(\w+)\s*\(", row)
            if match:
                pending.append((match[1], i, indent))
        for name, start, depth in pending:
            yield Scope(name, start, len(lines), depth)
    elif path.endswith(".java"):
        # Braces in comments and string literals do not delimit Java methods.
        clean = re.sub(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""",
                       lambda m: "\n" * m[0].count("\n"), "\n".join(lines), flags=re.S)
        blocks = []
        start, lineno = 0, 1
        for token in re.finditer(r"[;{}\n]", clean):
            if token[0] == "\n":
                lineno += 1
                continue
            if token[0] == "{":
                signature = clean[start:token.start()].strip()
                method = re.search(r"\b(\w+)\s*\([^()]*\)\s*(?:throws\s+[\w.,\s]+)?$", signature)
                is_type = re.search(r"\b(new|record|class|enum|interface)\b", signature)
                if method and not is_type and method[1] not in {
                    "if", "for", "while", "switch", "try", "catch", "synchronized"
                }:
                    blocks.append((method[1], lineno - signature.count("\n")))
                else:
                    blocks.append(None)
            elif token[0] == "}" and blocks:
                block = blocks.pop()
                if block:
                    yield Scope(*block, lineno)
            start = token.end()


def _blame(repo, base, path, ranges, emails):
    args = [f"-L{start},{end}" for start, end in sorted(ranges)]
    data = _git(repo, "blame", "--line-porcelain", "--no-textconv", *args, base, "--", path)
    authors = {}
    for row in data.split("\n"):
        if re.match(r"^[0-9a-f]{40,64} ", row):
            sha, _, number, *_ = row.split()
        elif row.startswith("author-mail <") and row[13:-1].casefold() in emails:
            authors[int(number)] = sha
    return authors


def _local_file(repo, base, path):
    entry = _git(repo, "ls-tree", "-z", base, "--", path)
    if not entry:
        raise ValueError("基线中找不到旧路径")
    mode, kind, oid = entry.split("\t", 1)[0].split()
    if kind != "blob":
        raise ValueError("非普通文件")
    # GitLab's raw patch drops incomplete UTF-8 sequences in legacy translations.
    blob = _git(repo, "cat-file", "blob", oid, errors="ignore" if path.endswith(".properties") else "replace")
    return mode, blob.removesuffix("\n").split("\n") if blob else []


def _remote_file(blame, emails, messages):
    if not isinstance(blame, list):
        raise ValueError("GitLab blame 数据格式异常")
    lines, mine = [], {}
    for block in blame:
        if not isinstance(block, dict) or not isinstance(block.get("commit"), dict):
            raise ValueError("GitLab blame 缺少提交信息")
        commit = block["commit"]
        sha, email = commit.get("id"), commit.get("author_email")
        if not _SHA.fullmatch(str(sha)) or not isinstance(email, str) or not email:
            raise ValueError("GitLab blame 数据不完整")
        if not isinstance(block.get("lines"), list) or not all(isinstance(s, str) for s in block["lines"]):
            raise ValueError("GitLab blame 缺少原文")
        first = len(lines) + 1
        lines.extend(block["lines"])
        if email.casefold() in emails:
            messages[sha] = (commit.get("message") or commit.get("title") or "").strip()
            mine.update(dict.fromkeys(range(first, len(lines) + 1), sha))
    return lines, mine


def _file_matches(repo, base, change, emails, messages):
    if change.get("new_file"):
        return
    path = change["old_path"]
    if change.get("blame_error"):
        raise ValueError(change["blame_error"])
    diff = change.get("diff")
    if any(change.get(key) for key in ("too_large", "collapsed", "truncated")):
        raise ValueError("GitLab 未返回完整 diff")
    if not diff and (change.get("renamed_file") or change.get("a_mode") != change.get("b_mode")):
        return
    if not diff:
        raise ValueError("GitLab 返回空 diff，无法确认变更")
    if not path or "\0" in path or any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError("无效旧路径")
    if change.get("blame") is not None:
        mode = change.get("a_mode")
        lines, mine = _remote_file(change["blame"], emails, messages)
    else:
        mode, lines = _local_file(repo, base, path)
        mine = None
    hunks = list(_hunks(diff, lines))
    additions = {}
    for h in hunks:
        for _, text in h.added:
            if len(text.strip()) >= 16:
                additions.setdefault(text.strip(), h)
    scopes = list(_scopes(path, lines))
    nearby = [[s for s in scopes if s.touches(h)] for h in hunks]
    ranges = {(s.start, s.end) for group in nearby for s in group}
    ranges.update((min(h.removed), max(h.removed)) for h in hunks if h.removed)
    if not ranges:
        return
    if mine is None:
        mine = _blame(repo, base, path, ranges, emails)
    for hunk, group in zip(hunks, nearby):
        selected = mine.keys() & hunk.removed
        kind = "link" if mode == "120000" else "direct"
        if not selected:
            kind = "related"
            selected = {
                n for n in mine if any(s.start <= n <= s.end for s in group)
                and re.search(r"\w", lines[n - 1])
                and not lines[n - 1].lstrip().startswith(("#", "//", "*", "/*", "@"))
            }
        by_commit = {}
        for n in sorted(selected):
            by_commit.setdefault(mine[n], []).append(n)
        for commit, numbers in by_commit.items():
            n = numbers[0]
            if commit not in messages:
                messages[commit] = _git(repo, "show", "-s", "--format=%B", commit).strip()
            message = messages[commit]
            context = "\n".join(f"{i}: {lines[i-1]}" for i in range(max(1, n-6), min(len(lines), n+6)+1))
            hit = dict(
                kind=kind, path=path, new_path=change.get("new_path") or path,
                line=n, code=lines[n - 1], commit=commit, subject=message.partition("\n")[0],
                message=message, diff=hunk.text, context=context, count=len(numbers),
                function=next((s.name for s in group if s.start <= n <= s.end), ""),
            )
            if kind == "direct":
                for number in numbers:
                    moved = additions.get(lines[number - 1].strip())
                    if moved is not None and moved is not hunk:
                        hit["relocated_diff"] = moved.text
                        break
            yield hit


def match_changes(repo: Path, base: str, changes: list[dict], emails: set[str]) -> tuple[list[dict], list[str]]:
    hits, warnings, messages = [], [], {}
    emails = {email.strip().casefold() for email in emails if email.strip()}
    if not emails:
        return [], ["未配置 Git 作者邮箱"]
    if not _SHA.fullmatch(base or ""):
        return [], ["缺少有效的 MR 基线提交 SHA"]
    for change in changes:
        try:
            hits.extend(_file_matches(repo, base, change, emails, messages))
        except (KeyError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            warnings.append(f"{change.get('old_path', '?')} · {exc}")
    return hits, warnings
