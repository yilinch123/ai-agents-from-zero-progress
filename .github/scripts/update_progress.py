#!/usr/bin/env python3
"""以「学习进度打卡」Issue 的复选框为真值来源，自动记完成时间并同步 README / 打卡记录。

在 GitHub 网页的 Issue 里点击任务清单复选框会触发 issues: edited 事件，
工作流随后运行本脚本：
  1. 给新勾选的章节补上完成时间（北京时间，含时分秒），取消勾选则清掉
  2. 仅当有变化时把时间写回 Issue，避免无限循环
  3. 把勾选状态同步到 README.md 的清单、进度总览区块和 LEARNING-LOG.md
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.request
from collections import defaultdict
from pathlib import Path

README = Path("README.md")
LOG = Path("LEARNING-LOG.md")
LOCAL_ISSUE = Path("ISSUE_BODY.md")
ISSUE_TITLE = "学习进度打卡"

NOW = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")

TASK_RE = re.compile(r"^- \[([ xX])\] (.+)$")
STAGE_RE = re.compile(r"^## (\d{2}) (.+)$")
DATE_RE = re.compile(r"\s*·\s*✅\s*(\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}:\d{2})?)\s*$")
LINK_RE = re.compile(r"\[([^\]]+)\]\(<([^>]+)>\)")
BLOCK_RE = re.compile(r"<!-- PROGRESS:START -->.*?<!-- PROGRESS:END -->", re.S)

TOKEN = os.environ.get("GITHUB_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "")
EVENT_NAME = os.environ.get("GITHUB_EVENT_NAME", "")
EVENT_PATH = os.environ.get("GITHUB_EVENT_PATH", "")


def api(method: str, path: str, data: dict | None = None):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        data=json.dumps(data).encode() if data is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "learning-progress-bot",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_issue() -> tuple[int, str]:
    if EVENT_NAME == "issues" and EVENT_PATH and Path(EVENT_PATH).exists():
        issue = json.loads(Path(EVENT_PATH).read_text(encoding="utf-8"))["issue"]
        return int(issue["number"]), issue.get("body") or ""
    if TOKEN and REPO:
        for issue in api("GET", f"/repos/{REPO}/issues?state=open&per_page=100"):
            if issue.get("title") == ISSUE_TITLE:
                return int(issue["number"]), issue.get("body") or ""
        raise SystemExit(f"找不到标题为「{ISSUE_TITLE}」的 Issue，请先创建它")
    return 0, LOCAL_ISSUE.read_text(encoding="utf-8") if LOCAL_ISSUE.exists() else ""


def save_issue(number: int, body: str) -> None:
    if TOKEN and REPO and number:
        api("PATCH", f"/repos/{REPO}/issues/{number}", {"body": body})
        print(f"已把完成时间写回 Issue #{number}")
    elif LOCAL_ISSUE.exists():
        LOCAL_ISSUE.write_text(body, encoding="utf-8", newline="\n")
        print("本地模式：已把完成时间写回 ISSUE_BODY.md（模拟）")
    else:
        print("本地模式：跳过回写")


def key_of(body: str) -> str:
    m = LINK_RE.search(body)
    return m.group(2) if m else body


def title_of(body: str) -> str:
    return LINK_RE.sub(r"\1", body).strip()


def bar(done: int, total: int, width: int = 20) -> str:
    filled = 0 if total == 0 else round(width * done / total)
    return "█" * filled + "░" * (width - filled)


def pct(done: int, total: int) -> int:
    return 0 if total == 0 else round(100 * done / total)


def parse_checklist(text: str):
    """返回 (处理后的正文, 章节状态, 阶段统计, 打卡记录)。"""
    stages: dict[str, dict[str, int]] = {}
    state: dict[str, tuple[bool, str]] = {}
    records: list[tuple[str, str, str]] = []
    current = "其他"
    out: list[str] = []
    for line in text.splitlines():
        sm = STAGE_RE.match(line)
        if sm:
            current = f"{sm.group(1)} {sm.group(2)}"
            stages.setdefault(current, {"total": 0, "done": 0})
            out.append(line)
            continue
        tm = TASK_RE.match(line)
        if not tm:
            out.append(line)
            continue
        checked = tm.group(1).lower() == "x"
        body = tm.group(2)
        dm = DATE_RE.search(body)
        body = DATE_RE.sub("", body).rstrip()
        st = stages.setdefault(current, {"total": 0, "done": 0})
        st["total"] += 1
        if checked:
            stamp = dm.group(1) if dm else NOW
            out.append(f"- [x] {body} · ✅ {stamp}")
            st["done"] += 1
            records.append((stamp, title_of(body), current))
            state[key_of(body)] = (True, stamp)
        else:
            out.append(f"- [ ] {body}")
            state[key_of(body)] = (False, "")
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), state, stages, records


def group_by_day(records) -> dict[str, list[tuple[str, str, str]]]:
    by_date: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for stamp, title, stage in records:
        by_date[stamp[:10]].append((stamp, title, stage))
    return by_date


def build_block(stages, records) -> str:
    total = sum(s["total"] for s in stages.values())
    done = sum(s["done"] for s in stages.values())
    rows = ["| 阶段 | 完成 | 进度 |", "| --- | --- | --- |"]
    for name, s in stages.items():
        rows.append(f"| {name} | {s['done']} / {s['total']} | `{bar(s['done'], s['total'], 10)}` |")
    by_date = group_by_day(records)
    dates = sorted(by_date, reverse=True)
    latest_stamp = max(r[0] for r in records) if records else ""
    latest = f"{latest_stamp}（{len(by_date[dates[0]])} 章）" if dates else "暂无"
    return "\n".join([
        "<!-- PROGRESS:START -->",
        "### 学习总览",
        "",
        f"**已完成 {done} / {total} 章（{pct(done, total)}%）**",
        "",
        f"`{bar(done, total)}` {pct(done, total)}%",
        "",
        *rows,
        "",
        f"累计打卡 {len(dates)} 天 · 最近打卡：{latest} · [查看完整打卡记录](LEARNING-LOG.md)",
        "<!-- PROGRESS:END -->",
    ])


def build_log(records) -> str:
    by_date = group_by_day(records)
    dates = sorted(by_date, reverse=True)
    week = "一二三四五六日"
    log = ["# 打卡记录", "", "> 由 GitHub Actions 自动生成，请勿手动编辑；数据来源是「学习进度打卡」Issue 的勾选时间。", ""]
    if not dates:
        log += ["还没有打卡记录。去 [学习进度打卡 Issue](../../issues) 点第一个方框吧。"]
    else:
        for d in dates:
            wd = week[dt.date.fromisoformat(d).weekday()]
            log += [f"## {d}（周{wd}）", ""]
            for stamp, title, stage in sorted(by_date[d]):
                when = stamp[11:] if len(stamp) > 10 else stamp[:10]
                log.append(f"- {when}  · {title}  · {stage}")
            log.append("")
    return "\n".join(log).rstrip() + "\n"


def main() -> None:
    number, issue_body = load_issue()
    new_body, state, stages, records = parse_checklist(issue_body)
    if new_body != issue_body:
        save_issue(number, new_body)

    text = README.read_text(encoding="utf-8")
    out: list[str] = []
    for line in text.splitlines():
        tm = TASK_RE.match(line)
        if tm:
            body = DATE_RE.sub("", tm.group(2)).rstrip()
            if key_of(body) in state:
                checked, stamp = state[key_of(body)]
                line = f"- [{'x' if checked else ' '}] {body}" + (f" · ✅ {stamp}" if checked else "")
        out.append(line)
    readme_new = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    readme_new = BLOCK_RE.sub(lambda _: build_block(stages, records), readme_new)
    log_new = build_log(records)

    if README.read_text(encoding="utf-8") != readme_new:
        README.write_text(readme_new, encoding="utf-8", newline="\n")
    if not LOG.exists() or LOG.read_text(encoding="utf-8") != log_new:
        LOG.write_text(log_new, encoding="utf-8", newline="\n")
    done = sum(s["done"] for s in stages.values())
    total = sum(s["total"] for s in stages.values())
    print(f"已完成 {done}/{total} 章，累计打卡 {len(group_by_day(records))} 天，时间基准 {NOW}")


if __name__ == "__main__":
    main()
