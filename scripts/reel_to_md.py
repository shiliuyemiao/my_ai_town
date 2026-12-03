#!/usr/bin/env python3
"""把一卷录像转成 Markdown 复盘战报（只读，不改录像；只用标准库）。

用法：
    python3 scripts/reel_to_md.py <路径> [-o 输出]

<路径> 可以是：
    · 一卷的目录（里面有 header.json 和 NNN.jsonl / NNN.jsonl.gz）
    · 一段文件（NNN.jsonl 或 NNN.jsonl.gz），说明取它所在目录的 header.json
    · 小镇目录（里面有 recordings/）：把每一卷都转出来，-o 要是目录

行的写法见 crates/host/src/recording.rs：每行一条 JSON，t 是离这一卷开头的毫秒数——
{"t","m":广播消息}、{"t","k":完整名册}、{"t","d":名册变化}。这里只取两样：
世界日志（m 里的 event）和狼人杀的上帝视角（名册里的 game_mode）。
"""

import argparse
import gzip
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROLE = {
    "wolf": "狼人",
    "seer": "预言家",
    "witch": "女巫",
    "hunter": "猎人",
    "guard": "守卫",
    "villager": "平民",
}
OUT = {"killed": "被刀", "poisoned": "被毒", "exiled": "放逐", "shot": "中枪", "died": "倒下"}
NIGHT_OUT = ("killed", "poisoned")


def read_rows(path: Path):
    """一段里的每一行；最后一行没写完（进程意外退出）就到此为止。"""
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        with opener(path, "rt", encoding="utf-8") as stream:
            for raw in stream:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    yield json.loads(raw)
                except json.JSONDecodeError:
                    return
    except (OSError, EOFError, gzip.BadGzipFile) as error:
        print(f"跳过读不出的段 {path.name}：{error}", file=sys.stderr)


def segments(reel: Path):
    """一卷里的各段，按段号排；同一段原文和压缩都在时取压缩的。"""
    picked: dict[str, Path] = {}
    for path in sorted(reel.iterdir()):
        name = path.name
        if name.endswith(".jsonl.gz"):
            key = name[: -len(".jsonl.gz")]
        elif name.endswith(".jsonl"):
            key = name[: -len(".jsonl")]
        else:
            continue
        if key not in picked or name.endswith(".gz"):
            picked[key] = path
    return [picked[key] for key in sorted(picked)]


def display_day(text: str) -> str:
    """「D3」写成「第 3 天」，和界面一致。"""
    return re.sub(r"(^|[^A-Za-z0-9_])D(\d+)(?![A-Za-z0-9_])", r"\1第 \2 天", text)


def strip_clock(text: str) -> str:
    """服务端部分文字自带「[D1 07:17]」前缀，时间线里已经有了，去掉。"""
    return re.sub(r"^\[D\d+\s+\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", text)


def collect(paths):
    """读所有段：世界日志按先后放进 events，狼人杀的上帝视角放进 views。"""
    events: list[dict] = []
    views: list[dict] = []
    rows = 0
    for path in paths:
        for row in read_rows(path):
            rows += 1
            message = row.get("m")
            if isinstance(message, dict):
                if message.get("type") == "event" and message.get("kind") != "model":
                    events.append(message)
                continue
            roster = row.get("k")
            if not isinstance(roster, dict):
                delta = row.get("d")
                roster = delta.get("s") if isinstance(delta, dict) else None
            if not isinstance(roster, dict):
                continue
            view = roster.get("game_mode")
            if isinstance(view, dict) and view.get("kind") == "werewolf":
                views.append(view)
    return rows, events, views


def werewolf_report(views: list[dict]) -> list[str]:
    """狼人杀战报：座位表、每天的票型 / 夜里各身份的选择 / 天亮倒下的人、结局。"""
    if not views:
        return []
    last = views[-1]
    seats = last.get("seats") or []

    def label(seat) -> str:
        for s in seats:
            if s.get("seat") == seat:
                return f"{seat} 号 {s.get('name', '')}"
        return f"{seat} 号"

    out = ["## 狼人杀（上帝视角）", "", "| 座号 | 名字 | 身份 | 出局 |", "|---|---|---|---|"]
    for s in seats:
        how = s.get("out")
        when = ""
        if how and s.get("out_day"):
            when = f"第 {s['out_day']} {'夜' if how in NIGHT_OUT else '天'} · "
        out.append(
            f"| {s.get('seat')} | {s.get('name', '')} | {ROLE.get(s.get('role'), s.get('role'))} "
            f"| {when + OUT.get(how, how) if how else '存活'} |"
        )
    out.append("")

    days: dict[int, dict] = {}
    for view in views:
        day = view.get("day") or 0
        if day <= 0:
            continue
        record = days.setdefault(day, {"ballots": None, "night": None, "dawn": None})
        if view.get("revealed") and view.get("ballots"):
            record["ballots"] = view["ballots"]
        night = view.get("night")
        # 今晚，或天亮后还留着昨晚那一份
        if isinstance(night, dict) and night.get("night") == day:
            record["night"] = night
        # 天亮公布的死讯属于前一夜
        if view.get("phase") == "day" and day > 1:
            days.setdefault(day - 1, {"ballots": None, "night": None, "dawn": None})["dawn"] = (
                view.get("dawn") or []
            )

    for day in sorted(days):
        record = days[day]
        out += [f"### 第 {day} 天", ""]
        ballots = record["ballots"]
        if ballots:
            groups: dict[int, list[int]] = {}
            abstain: list[int] = []
            for ballot in ballots:
                target = ballot.get("target")
                if target:
                    groups.setdefault(target, []).append(ballot.get("voter"))
                else:
                    abstain.append(ballot.get("voter"))
            for target, voters in sorted(groups.items(), key=lambda kv: -len(kv[1])):
                who = "、".join(str(v) for v in voters)
                out.append(f"- 票型：{label(target)} {len(voters)} 票（{who} 号投）")
            if abstain:
                out.append(f"- 弃票：{'、'.join(str(v) for v in abstain)} 号")
            for ballot in ballots:
                if ballot.get("reason") and ballot.get("target"):
                    out.append(
                        f"  - {ballot.get('voter')} 号投 {ballot.get('target')} 号：{ballot['reason']}"
                    )
        elif day == 1:
            out.append("- 相识日，不投票")
        else:
            out.append("- 没有亮票")
        night = record["night"]
        if night:
            parts = [f"狼人刀 {label(night['kill'])}" if night.get("kill") else "狼人没定下刀口"]
            if any(s.get("role") == "guard" for s in seats):
                parts.append(f"守卫守 {label(night['guard'])}" if night.get("guard") else "守卫没选")
            check = night.get("check")
            if check:
                parts.append(f"预言家验 {label(check.get('seat'))}（{'狼人' if check.get('wolf') else '好人'}）")
            if night.get("save"):
                parts.append("女巫用解药")
            if night.get("poison"):
                parts.append(f"女巫毒 {label(night['poison'])}")
            out.append("- 夜里：" + "；".join(parts))
            fallen = record["dawn"]
            if fallen is None:
                out.append("- 天亮：这一夜还没到天亮")
            elif fallen:
                out.append("- 天亮倒下：" + "、".join(label(seat) for seat in fallen))
            else:
                out.append("- 天亮：平安夜")
        out.append("")
    if last.get("winner"):
        out += [f"### 结局：{'好人胜利' if last['winner'] == 'good' else '狼人胜利'}", ""]
    return out


def timeline(events: list[dict]) -> list[str]:
    """世界日志按天分段；玩法里的发言带座号和场合，重要事件加粗。"""
    out = ["## 时间线", ""]
    day = None
    for event in events:
        clock = event.get("clock") or ""
        head, _, time = clock.partition(" ")
        if head and head != day:
            day = head
            if out and out[-1]:
                out.append("")
            out += [f"### {display_day(head)}", ""]
        text = strip_clock(event.get("text") or "")
        who = (event.get("actor") or {}).get("name") or "?"
        speech = event.get("speech")
        if isinstance(speech, dict):
            seat = f"（{speech['seat']} 号）" if speech.get("seat") else ""
            occasion = f" · {speech['occasion']}" if speech.get("occasion") else ""
            out.append(f"- {time} **{who}**{seat}{occasion}：{speech.get('text') or text}")
        elif event.get("alert"):
            out.append(f"- {time} **{text}**")
        else:
            out.append(f"- {time} {text}")
    return out


def stamp(ms) -> str:
    if not ms:
        return "—"
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def convert(reel: Path, paths: list[Path]) -> str:
    header = {}
    header_path = reel / "header.json"
    if header_path.is_file():
        try:
            header = json.loads(header_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            header = {}
    rows, events, views = collect(paths)
    lines = [f"# 录像战报：{header.get('id') or reel.name}", ""]
    if header:
        lines += [
            f"- 小镇：{header.get('town_id') or '—'}　世界：{header.get('world_id') or '—'}",
            f"- 录制：{stamp(header.get('started_at'))} → {stamp(header.get('ended_at'))}",
            f"- 模拟时钟：{header.get('from_clock') or '—'} → {header.get('to_clock') or '—'}",
        ]
    lines += [f"- 读了 {len(paths)} 段、{rows} 行；世界日志 {len(events)} 条", ""]
    lines += werewolf_report(views)
    lines += timeline(events)
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="把一卷录像转成 Markdown 复盘战报")
    parser.add_argument("path", help="一卷的目录、一段文件，或带 recordings/ 的小镇目录")
    parser.add_argument("-o", "--output", help="输出文件；转整个小镇时要是目录（默认打到标准输出）")
    args = parser.parse_args()
    path = Path(args.path).expanduser()
    if not path.exists():
        print(f"没有这个路径：{path}", file=sys.stderr)
        return 2

    if path.is_file():
        jobs = [(path.parent, [path])]
        whole_town = False
    elif (path / "header.json").is_file():
        jobs = [(path, segments(path))]
        whole_town = False
    elif (path / "recordings").is_dir():
        jobs = [
            (reel, segments(reel))
            for reel in sorted((path / "recordings").iterdir())
            if reel.is_dir() and (reel / "header.json").is_file()
        ]
        whole_town = True
    else:
        print(f"认不出这个目录：{path}（要有 header.json 或 recordings/）", file=sys.stderr)
        return 2
    if not jobs:
        print("没有找到可以转的录像", file=sys.stderr)
        return 1

    output = Path(args.output).expanduser() if args.output else None
    if output and whole_town:
        output.mkdir(parents=True, exist_ok=True)
    for reel, paths in jobs:
        report = convert(reel, paths)
        if not output:
            sys.stdout.write(report)
        elif whole_town:
            target = output / f"{reel.name}.md"
            target.write_text(report, encoding="utf-8")
            print(f"写出 {target}")
        else:
            output.write_text(report, encoding="utf-8")
            print(f"写出 {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
