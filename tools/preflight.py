#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
提交前体检：把三类最容易发生、且后果最重的问题在提交/推送前拦下来。

  1. 垃圾文件混入（.DS_Store、Office 锁文件 .~xxx、*.bak.xlsx、__pycache__）
  2. 密钥泄露（sk-、ghp_、AKIA、明文 api_key）
  3. 落后远端还硬推（会把别人刚推的改动顶掉）

用法：
    python3 tools/preflight.py            # 体检工作区（提交前）
    python3 tools/preflight.py --push     # 额外检查是否落后远端（推送前）
    python3 tools/preflight.py --all      # 连未跟踪文件一起查

退出码：0 通过；1 有阻断项；2 只有警告。
"""
import argparse
import os
import re
import subprocess
import sys

# ---------- 禁入文件名 ----------
BAD_NAME = [
    (re.compile(r"(^|/)\.DS_Store$"), ".DS_Store 是 macOS 目录缓存，不该进版本库"),
    (re.compile(r"(^|/)\.~.*\.(xlsx|xls|docx|doc|pptx)$"), "Office 锁文件（文件正被打开时生成），关掉文件后重试"),
    (re.compile(r"(^|/)~\$.*"), "Office 锁文件（Windows 风格），不该进版本库"),
    (re.compile(r"\.bak(\.xlsx|\.docx)?$"), "本地备份文件，可随时重新生成"),
    (re.compile(r"__pycache__/|\.pyc$"), "Python 字节码缓存"),
    (re.compile(r"(^|/)\.env$|(^|/)\.env\.(?!example)"), "环境变量文件，可能含密钥"),
    (re.compile(r"config\.local\.json$"), "本地配置，可能含密钥"),
]

# ---------- 密钥特征 ----------
SECRET = [
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "疑似 OpenAI / 通用 API Key（sk- 开头）"),
    (re.compile(r"ghp_[A-Za-z0-9]{30,}"), "疑似 GitHub Personal Access Token（ghp_）"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{40,}"), "疑似 GitHub 细粒度 Token"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "疑似 AWS Access Key"),
    (re.compile(r"""(?i)(api[_-]?key|secret|token)\s*[:=]\s*["'][^"'\s]{16,}["']"""), "疑似明文写入的密钥"),
]

TEXT_EXT = {".py", ".js", ".json", ".md", ".txt", ".yml", ".yaml", ".sh",
            ".html", ".css", ".toml", ".ini", ".cfg", ".csv", ".jsonl"}

MAX_MB = 20


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    return r.stdout.strip(), r.returncode


def staged_files(include_untracked=False):
    if include_untracked:
        out, _ = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    else:
        out, _ = git("diff", "--cached", "--name-only", "-z")
    return [f for f in out.split("\0") if f]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="同时检查是否落后远端")
    ap.add_argument("--all", action="store_true", help="连未跟踪文件一起检查")
    args = ap.parse_args()

    blockers, warnings = [], []

    # 0. 是不是 git 仓库
    _, rc = git("rev-parse", "--is-inside-work-tree")
    if rc != 0:
        sys.exit("不在 git 仓库里")

    files = staged_files(args.all)
    if not files and not args.push:
        print("没有暂存任何文件（git add 之后再跑，或加 --all 查全部）。")

    # 1. 垃圾文件
    for f in files:
        for pat, why in BAD_NAME:
            if pat.search(f):
                blockers.append(f"垃圾文件：{f}\n    → {why}")
                break

    # 2. 大文件
    for f in files:
        if os.path.exists(f):
            mb = os.path.getsize(f) / 1024 / 1024
            if mb > MAX_MB:
                warnings.append(f"大文件：{f}（{mb:.1f} MB）\n    → 确认真的要入库；二进制文件一旦提交，历史里永久占空间")

    # 3. 密钥
    for f in files:
        if os.path.splitext(f)[1].lower() not in TEXT_EXT:
            continue
        if not os.path.exists(f):
            continue
        try:
            text = open(f, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        for pat, why in SECRET:
            m = pat.search(text)
            if m:
                shown = m.group(0)
                shown = shown[:10] + "…" + shown[-4:] if len(shown) > 18 else shown
                blockers.append(f"疑似密钥：{f}\n    → {why}：{shown}")

    # 4. 落后远端
    if args.push:
        up, rc = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        if rc != 0:
            warnings.append("当前分支没有设置上游，首次推送可以忽略")
        else:
            behind, _ = git("rev-list", "--count", f"HEAD..{up}")
            ahead, _ = git("rev-list", "--count", f"{up}..HEAD")
            if behind.isdigit() and int(behind) > 0:
                blockers.append(
                    f"落后远端 {behind} 个提交\n"
                    f"    → 先 `git pull --rebase`，再推。直接推可能被拒，"
                    f"用 --force 则会覆盖别人的提交")
            print(f"进度：领先 {ahead or 0}，落后 {behind or 0}")

        # 别人是否改了你正在改的同一份二进制文件
        changed, _ = git("diff", "--name-only", f"{up}..HEAD")
        touched, _ = git("diff", "--name-only", "HEAD")
        both = set(changed.split()) & set(touched.split())
        bins = [f for f in both if os.path.splitext(f)[1].lower() in
                {".xlsx", ".docx", ".pptx", ".pdf"}]
        for f in bins:
            warnings.append(
                f"你可能与远端改动冲突：{f}\n"
                f"    → 远端也改过这个文件，而你本地又改了。先 `git pull --rebase`，"
                f"若报 binary 冲突，用 `python3 tools/xlsx_cell_diff.py {f} --against {up}` 逐格比对")

    # 输出
    print("=" * 70)
    if blockers:
        print(f"❌ 阻断项 {len(blockers)} 个（修好才能提交/推送）")
        for b in blockers:
            print("  • " + b)
        print()
    if warnings:
        print(f"⚠️  提醒 {len(warnings)} 个（不阻断，但请确认）")
        for w in warnings:
            print("  • " + w)
        print()
    if not blockers and not warnings:
        print("✅ 体检通过")
        print("=" * 70)
        return 0

    print("=" * 70)
    if blockers:
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
