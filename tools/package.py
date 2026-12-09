# -*- coding: utf-8 -*-
"""打提交包：把运行必需的文件收进 dist/O2_提交包.zip。

    python3 tools/package.py            # 生成 dist/O2_提交包.zip
    python3 tools/package.py --check     # 只检查清单，不打包

判断标准：评委拿到 zip 解压后，不联网、不装包、不配密钥也要能跑起产品审核台和五命令。
"""
import argparse
import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
NAME = "O2_提交包"

INCLUDE_DIRS = ["policy", "artifacts", "plugins", "产品审核台", "output", "tools",
                "state"]   # state：导入规则、激活指针、覆盖层产物，缺了导入规则就不生效
SERVER_FILES = [
    "index11_server.py", "audit_runtime.py", "audit_service.py", "evaluation_service.py",
    "rule_admin.py", "case_store.py", "dashboard.py", "gap_ledger.py", "ingest.py",
    "model_settings.py", "plugin_registry.py", "precheck.py", "shot_guide.py",
    "declaration_ocr.swift", "requirements.txt",
]
WEB_FILES = ["entry.html", "index11.html", "index11-data.js", "report_data.js"]
INCLUDE_FILES = [
    *SERVER_FILES,
    *WEB_FILES,
    "output/README_提交.md",
    "output/requirements.txt",
    "规则台账_62行判定口径补全.xlsx",
]
# 实时评估要用的公开开发集：输入清单、93 张图、参考答案、最小对接样例的规则/配置
PUBLIC = "O2_AI商品审核官_资料包"
PUBLIC_DIRS = [
    PUBLIC + "/03_公开开发集/inputs",
    PUBLIC + "/04_最小对接样例",
]
PUBLIC_FILES = [
    PUBLIC + "/03_公开开发集/references/audit_gold.jsonl",
    PUBLIC + "/03_公开开发集/reference_predictions.jsonl",
    PUBLIC + "/03_公开开发集/metric_reference.py",
    PUBLIC + "/03_公开开发集/README.md",
]
# output 里只带结论性文件，备份台账与旧构建目录不进包
OUTPUT_ALLOW = {
    "README_提交.md", "requirements.txt",
    "O2_端到端识图实测_DeepSeek.md", "O2_B001自测_引擎判定核对.md",
    "selftest_b001.py", "演示脚本.md", "资源与耗时说明.md",
    "lfunc_report.json",
}
OUTPUT_DIRS = {"runs"}

SKIP_NAMES = {".DS_Store", "__pycache__", ".git", ".pytest_cache"}
SKIP_SUFFIX = {".pyc", ".pyo"}


def want(rel: Path) -> bool:
    parts = rel.parts
    # 新检出的仓库可能只有 policy 下的入库缓存，打包时放到引擎读取的位置。
    if parts[:2] == ("policy", ".observe_cache") and (ROOT / "artifacts" / Path(*parts[1:])).is_file():
        return False
    if any(p in SKIP_NAMES for p in parts):
        return False
    if rel.suffix in SKIP_SUFFIX:
        return False
    if parts and parts[0] == "output":
        if len(parts) == 1:
            return True
        head = parts[1]
        return head in OUTPUT_ALLOW or head in OUTPUT_DIRS
    return True


def collect():
    files = []
    for d in INCLUDE_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if want(rel):
                files.append(rel)
    for d in PUBLIC_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file():
                rel = path.relative_to(ROOT)
                if want(rel):
                    files.append(rel)
    for f in INCLUDE_FILES + PUBLIC_FILES:
        p = ROOT / f
        if p.is_file():
            files.append(Path(f))
    # 去重并保持稳定顺序
    return sorted(set(files), key=lambda x: x.as_posix())


def check(files):
    required = [
        "policy/app.py", "policy/engine/observe.py", "policy/engine/decide.py",
        "artifacts/engine/policy.json", "artifacts/artifact_manifest.json",
        *SERVER_FILES,
        *WEB_FILES,
        "output/README_提交.md",
        PUBLIC + "/03_公开开发集/inputs/audit_inputs.jsonl",
        PUBLIC + "/03_公开开发集/references/audit_gold.jsonl",
        "policy/engine/locate.py",
        PUBLIC + "/03_公开开发集/inputs/assets/s016a70c6df81721c582e6d4edd80d0a2/fb0bde5cb891e840528ef6463750aa4cf.png",
    ]
    paths = {f.as_posix() for f in files}
    missing = [r for r in required if r not in paths]
    cache = [p for p in paths if "/.observe_cache/" in p]
    bbox = [p for p in paths if "/.bbox_cache/" in p]
    print(f"文件数：{len(files)}")
    print(f"观察缓存：{len(cache)} 条　证据框缓存：{len(bbox)} 条")
    if missing:
        print("缺少必需文件：\n  " + "\n  ".join(missing))
        return False
    print("必需文件齐全")
    return True


def build(files):
    DIST.mkdir(exist_ok=True)
    target = DIST / f"{NAME}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in files:
            src = ROOT / rel
            arc = Path(NAME) / rel
            if rel.as_posix() == "output/README_提交.md":
                arc = Path(NAME) / "README_提交.md"
            elif rel.parts[:2] == ("policy", ".observe_cache"):
                arc = Path(NAME) / "artifacts" / Path(*rel.parts[1:])
            zf.write(src, arc.as_posix())
    size = target.stat().st_size / 1024 / 1024
    print(f"已生成：{target}（{size:.1f} MB）")
    return target


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="只检查清单")
    args = ap.parse_args()
    files = collect()
    ok = check(files)
    if not ok:
        raise SystemExit(1)
    if not args.check:
        build(files)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
