# -*- coding: utf-8 -*-
"""O2 商品审核官 · 本地可试用成品

流程：图片 → 离线 OCR（macOS Vision）→ 字段抽取 → 事实卡 → 判定引擎 → 结论 + 证据

跑法：
    python3 demo/run.py
产出：
    demo/out/results.json   每个案例的结论、事实与证据框
    demo/index.html         可直接双击打开的试用页面
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ASSETS = ROOT / "产品审核台" / "assets" / "自测案例_C01-C12"
BIN = HERE / "bin" / "ocr"

sys.path.insert(0, str(ROOT / "sop" / "engine"))
from decide import decide  # noqa: E402


def ensure_ocr():
    if BIN.exists():
        return BIN
    BIN.parent.mkdir(parents=True, exist_ok=True)
    src = HERE / "ocr.swift"
    subprocess.run(["swiftc", "-O", str(src), "-o", str(BIN)], check=True)
    return BIN


def ocr(paths):
    out = subprocess.run([str(ensure_ocr()), *map(str, paths)],
                         capture_output=True, text=True, check=True).stdout
    pages = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        pages[d["file"]] = d
    return pages


def group_rows(page, tol=0.022):
    """按 y 中心把 OCR 行聚成表格行，行内按 x 排序。"""
    items = sorted(page.get("lines", []),
                   key=lambda l: (l["bbox"][1] + l["bbox"][3]) / 2)
    rows = []
    for l in items:
        cy = (l["bbox"][1] + l["bbox"][3]) / 2
        if rows and abs(rows[-1]["cy"] - cy) <= tol:
            rows[-1]["items"].append(l)
            rows[-1]["cy"] = (rows[-1]["cy"] + cy) / 2
        else:
            rows.append({"cy": cy, "items": [l]})
    for r in rows:
        r["items"].sort(key=lambda l: l["bbox"][0])
        r["text"] = " ".join(i["text"] for i in r["items"])
    return rows


def pick(rows, name):
    """在表格行里取「字段名 → 值」：字段写在行首，值在同行的右侧。"""
    for r in rows:
        cells = r["items"]
        head = cells[0]["text"].strip().rstrip("：:")
        if head == name:
            rest = "".join(c["text"] for c in cells[1:]).strip()
            bbox = None
            if len(cells) > 1:
                b = cells[1]["bbox"]
                bbox = [round(b[0], 4), round(b[1], 4), round(b[2], 4), round(b[3], 4)]
            return rest, bbox
    return None, None


def inline_field(rows, name):
    """包装上的「型号：EDU-1」这类同行写法。"""
    for r in rows:
        for c in r["items"]:
            m = re.match(r"^%s\s*[：:]\s*(.+)$" % re.escape(name), c["text"].strip())
            if m:
                b = c["bbox"]
                return m.group(1).strip(), [round(b[0], 4), round(b[1], 4),
                                            round(b[2], 4), round(b[3], 4)]
    return None, None


def split_models(s):
    if not s:
        return []
    return [x.strip() for x in re.split(r"[、,，;；/]", s) if x.strip()]


def analyse(case, pages, defaults, review_date, version):
    pack_files = [f for f in case["images"] if "pack" in f or "outer" in f]
    cert_files = [f for f in case["images"] if "cert" in f]

    pkg, cert = {}, {}
    unreadable = list(case.get("occluded") or [])
    evidence = []

    for f in pack_files:
        page = pages[f]
        rows = group_rows(page)
        model, mb = inline_field(rows, "型号")
        mid, ib = inline_field(rows, "材料编号")
        if model:
            pkg["model"] = model
            evidence.append({"file": f, "field": "型号", "value": model, "bbox": mb})
        if mid:
            pkg["material_id"] = mid
            evidence.append({"file": f, "field": "材料编号", "value": mid, "bbox": ib})

    if any("pack" in f or "outer" in f for f in case["images"]) and "model" not in pkg \
            and "package.model" not in unreadable:
        unreadable.append("package.model")

    for f in cert_files:
        page = pages[f]
        rows = group_rows(page)
        voided = any(r["text"].strip() == "作废" for r in rows)
        cmid, cb = pick(rows, "材料编号")
        cov, vb = pick(rows, "覆盖型号")
        vf, fb = pick(rows, "有效起始日")
        vt, tb = pick(rows, "有效截止日")
        if voided:
            # B001 第 5 项：作废文件不作有效证据，也不能单独满足要求
            cert = {"fields_complete": False, "voided": True,
                    "material_id": None, "covered_models": [],
                    "valid_from": None, "valid_to": None}
            evidence.append({"file": f, "field": "作废", "value": "存在作废标记",
                             "bbox": None})
            break
        cert = {"material_id": cmid, "covered_models": split_models(cov),
                "valid_from": vf, "valid_to": vt,
                "fields_complete": all([cmid, cov, vf, vt])}
        for label, v, b in [("材料编号", cmid, cb), ("覆盖型号", cov, vb),
                            ("有效起始日", vf, fb), ("有效截止日", vt, tb)]:
            if v:
                evidence.append({"file": f, "field": label, "value": v, "bbox": b})

    st = case.get("structure") or {}
    pkg.update({"same_label": st.get("same_label"),
                "carrier": st.get("carrier"),
                "tag_connected": st.get("tag_connected")})

    for k in ("package.model", "package.material_id"):
        if k in unreadable:
            pkg[k.split(".")[1]] = None

    task = {
        "audit_unit_id": case["id"],
        "rule_id": "B001",
        "rule_version": version,
        "review_date": review_date,
        "metadata": {
            "market": defaults["market"],
            "category": defaults["category"],
            "power_mode": defaults["power_mode"],
            "declared_model": case["declared_model"],
            "package_longest_edge_mm": case.get("package_longest_edge_mm",
                                                defaults["package_longest_edge_mm"]),
        },
    }
    facts = {
        "material_ok": True,
        "package": pkg,
        "cert": cert,
        "conflict": {"different_active_label_ids": False,
                     "same_id_different_period": False},
        "unreadable": unreadable,
    }
    policy = json.loads((ROOT / "sop" / f"B001-{version}.json").read_text(encoding="utf-8"))
    res = decide(task, facts, policy)
    res.pop("_debug", None)
    return res, facts, evidence


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--standalone", action="store_true", help="把图片内嵌，产出单文件 HTML")
    args = ap.parse_args(argv)
    cfg = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    names = sorted({f for c in cfg["cases"] for f in c["images"]})
    pages = ocr([ASSETS / n for n in names])

    out = []
    for case in cfg["cases"]:
        row = {"id": case["id"], "title": case["title"], "note": case["note"],
               "images": case["images"], "declared_model": case["declared_model"],
               "edge": case.get("package_longest_edge_mm",
                                cfg["defaults"]["package_longest_edge_mm"]),
               "structure": case.get("structure"), "versions": {}}
        for v in ("3.0", "3.1"):
            res, facts, ev = analyse(case, pages, cfg["defaults"],
                                     cfg["review_date"], v)
            row["versions"][v] = res
            row["facts"] = facts
            row["evidence"] = ev
        out.append(row)

    (HERE / "out").mkdir(exist_ok=True)
    (HERE / "out" / "results.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    html = render(out, pages, cfg)
    if args.standalone:
        html = render(out, pages, cfg, standalone=True)
        dest = HERE / "O2审核台_单文件.html"
    else:
        dest = HERE / "index.html"
    dest.write_text(html, encoding="utf-8")

    tally = {}
    for r in out:
        key = (r["versions"]["3.0"].get("label"), r["versions"]["3.1"].get("label"))
        tally[key] = tally.get(key, 0) + 1
    print(f"已跑 {len(out)} 个案例（每案两版规则）")
    print("3.0/3.1 结论分布：", tally)
    print("结果：demo/out/results.json")
    print("试用页：", dest.relative_to(ROOT))


def render(rows, pages, cfg, standalone=False):
    img_data = {}
    if standalone:
        import base64
        for n in sorted({f for r in rows for f in r["images"]}):
            b = (ASSETS / n).read_bytes()
            img_data[n] = "data:image/jpeg;base64," + base64.b64encode(b).decode()
    payload = json.dumps({"rows": rows, "imgData": img_data,
                          "pages": {k: {"lines": v.get("lines", []),
                                        "width": v.get("width"),
                                        "height": v.get("height")}
                                    for k, v in pages.items()},
                          "review_date": cfg["review_date"]},
                         ensure_ascii=False)
    return TEMPLATE.replace("__DATA__", payload)


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>O2 商品审核官 · 本地试用</title>
<style>
:root{--bg:#fff;--fg:#1a1a1a;--mu:#666;--ln:#e3e3e3;--acc:#185FA5;--ok:#3B6D11;--bad:#A32D2D;--warn:#854F0B;--soft:#f6f6f4}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--mu:#a0a0a0;--ln:#333;--acc:#85B7EB;--ok:#97C459;--bad:#F09595;--warn:#FAC775;--soft:#202020}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.65 -apple-system,"PingFang SC",sans-serif}
header{padding:22px 28px 14px;border-bottom:1px solid var(--ln)}
h1{font-size:19px;margin:0 0 6px;font-weight:600}
.sub{color:var(--mu);font-size:13px}
.wrap{display:grid;grid-template-columns:300px 1fr;min-height:calc(100vh - 90px)}
.list{border-right:1px solid var(--ln);overflow:auto;padding:10px}
.item{padding:9px 11px;border-radius:7px;cursor:pointer;margin-bottom:3px}
.item:hover{background:var(--soft)}
.item.on{background:var(--soft);box-shadow:inset 2px 0 0 var(--acc)}
.item b{font-weight:600;font-size:13px}
.item .t{color:var(--mu);font-size:12px;display:block;margin-top:2px}
.detail{padding:22px 26px;overflow:auto}
.h{font-size:16px;font-weight:600;margin:0 0 4px}
.badges{display:flex;gap:10px;margin:14px 0 6px;flex-wrap:wrap}
.badge{border:1px solid var(--ln);border-radius:8px;padding:8px 12px;min-width:132px}
.badge .k{font-size:11px;color:var(--mu)}
.badge .v{font-size:15px;font-weight:600;margin-top:2px}
.pass{color:var(--ok)}.reject{color:var(--bad)}.ambiguous{color:var(--warn)}
.reason{background:var(--soft);border-radius:8px;padding:10px 12px;margin:10px 0 16px;font-size:13px}
.shots{display:flex;gap:12px;flex-wrap:wrap;margin:6px 0 16px}
.shot{position:relative;border:1px solid var(--ln);border-radius:8px;overflow:hidden;width:300px}
.shot img{display:block;width:100%}
.box{position:absolute;border:1.5px solid rgba(24,95,165,.85);border-radius:2px;pointer-events:auto;background:rgba(24,95,165,.05)}
.box span{display:none;position:absolute;top:-19px;left:-2px;background:var(--acc);color:#fff;font-size:10px;padding:0 4px;border-radius:3px;white-space:nowrap;z-index:9}
.box:hover span{display:block}
body.noov .box{display:none}
details{margin:6px 0 16px}
summary{cursor:pointer;color:var(--mu);font-size:12.5px}
pre{background:var(--soft);padding:10px 12px;border-radius:8px;font-size:12px;line-height:1.7;overflow:auto;white-space:pre-wrap}
table{border-collapse:collapse;width:100%;margin:6px 0 18px;font-size:13px}
th,td{border-bottom:1px solid var(--ln);padding:6px 8px;text-align:left;vertical-align:top}
th{font-weight:600;color:var(--mu);font-size:12px}
code{background:var(--soft);padding:1px 5px;border-radius:4px;font-size:12px}
.note{color:var(--mu);font-size:12.5px;line-height:1.7}
.trace{margin:4px 0 0;padding-left:18px;font-size:12.5px;color:var(--mu)}
.trace li{margin:2px 0}
.tag{display:inline-block;font-size:11px;border:1px solid var(--ln);border-radius:999px;padding:1px 7px;color:var(--mu);margin-right:4px}
</style></head><body>
<header>
  <h1>O2 AI 商品审核官 · 本地试用</h1>
  <div class="sub">图片经本机 Vision 离线识图 → 抽取字段 → 按 B001 的 3.0 / 3.1 各判一次。审核基准日 2026-06-15。
  　<label style="cursor:pointer"><input type="checkbox" id="ov" checked> 显示识别框</label></div>
</header>
<div class="wrap"><div class="list" id="list"></div><div class="detail" id="detail"></div></div>
<script>
const D = __DATA__;
const LBL = {pass:"合格 pass", reject:"不合格 reject", ambiguous:"看不出 ambiguous"};
const CLS = {pass:"pass", reject:"reject", ambiguous:"ambiguous"};
function el(id){return document.getElementById(id);}
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function list(){
  el("list").innerHTML = D.rows.map((r,i)=>{
    const l = r.versions["3.0"].label;
    return `<div class="item ${i===0?"on":""}" data-i="${i}"><b>${r.id} · ${esc(r.title)}</b>
    <span class="t"><span class="${CLS[l]||""}">${l||"error"}</span> · ${r.edge}mm</span></div>`;
  }).join("");
  el("list").querySelectorAll(".item").forEach(n=>n.onclick=()=>{
    el("list").querySelectorAll(".item").forEach(x=>x.classList.remove("on"));
    n.classList.add("on"); detail(Number(n.dataset.i));
  });
}
function badges(r){
  return ["3.0","3.1"].map(v=>{
    const x=r.versions[v]; const l=x.label;
    return `<div class="badge"><div class="k">B001 · ${v}</div>
      <div class="v ${CLS[l]||""}">${LBL[l]||(x.execution_status||"error")}</div>
      <div class="k">${esc(x.reason_code)}</div></div>`;
  }).join("");
}
function shots(r){
  const imgs = `<div class="shots">`+r.images.map(f=>{
    const p = D.pages[f]||{}; const boxes=(p.lines||[]).map(l=>{
      const b=l.bbox;
      return `<div class="box" style="left:${b[0]*100}%;top:${b[1]*100}%;width:${(b[2]-b[0])*100}%;height:${(b[3]-b[1])*100}%"><span>${esc(l.text)}</span></div>`;
    }).join("");
    const src = (D.imgData && D.imgData[f]) || ("../产品审核台/assets/自测案例_C01-C12/" + encodeURIComponent(f));
    return `<div class="shot"><img src="${src}" title="${esc(f)}">${boxes}</div>`;
  }).join("")+`</div>`;
  const dump = r.images.map(f=>{
    const p=D.pages[f]||{};
    const lines=(p.lines||[]).map(l=>l.text).join(" ／ ");
    return `${f}\n  ${lines}`;
  }).join("\n\n");
  return imgs + `<details><summary>识别原文（本机 Vision 输出）</summary><pre>${esc(dump)}</pre></details>`;
}
function factsTable(f){
  const p=f.package||{}, c=f.cert||{};
  const rows=[
    ["包装 · 型号", p.model],["包装 · 材料编号", p.material_id],
    ["两字段同一标签", p.same_label],["标签载体", p.carrier],
    ["附签连接关系", p.tag_connected],
    ["证明 · 材料编号", c.material_id],["证明 · 覆盖型号", (c.covered_models||[]).join("、")],
    ["证明 · 有效期", (c.valid_from||"?")+" ~ "+(c.valid_to||"?")],
    ["证明 · 四字段齐全", c.fields_complete],["作废标记", c.voided?"存在":"无"],
    ["读不清项", (f.unreadable||[]).join("、")||"无"]
  ];
  return `<table><thead><tr><th style="width:190px">事实</th><th>抽取值</th></tr></thead><tbody>`+
    rows.map(([k,v])=>`<tr><td>${k}</td><td>${v===null||v===undefined?'<span class="note">未知</span>':esc(v)}</td></tr>`).join("")+
    `</tbody></table>`;
}
function trace(r,v){
  const t=r.versions[v].trace||[];
  return `<ul class="trace">`+t.map(([s,d,o])=>`<li>${s} · ${esc(d)}${o?" → <b>"+esc(o)+"</b>":""}</li>`).join("")+`</ul>`;
}
function detail(i){
  const r=D.rows[i];
  el("detail").innerHTML=`
    <div class="h">${r.id} · ${esc(r.title)}</div>
    <div class="note">申报型号 <code>${esc(r.declared_model)}</code>　包装最长边 <code>${r.edge}mm</code>　审核日 <code>${D.review_date}</code></div>
    <div class="badges">${badges(r)}</div>
    <div class="reason"><b>2 个版本的判定理由</b><br>
      3.0：${esc(r.versions["3.0"].reason)}<br>
      3.1：${esc(r.versions["3.1"].reason)}</div>
    ${shots(r)}
    <div class="note" style="margin-bottom:14px">蓝框是本机 Vision 识出来的文字位置，鼠标悬停可见识别内容。</div>
    <h3 style="font-size:14px;margin:16px 0 6px">抽取出的事实</h3>
    ${factsTable(r.facts)}
    <h3 style="font-size:14px;margin:16px 0 6px">按规则顺序走的判定轨迹</h3>
    <div class="note"><span class="tag">3.0</span></div>${trace(r,"3.0")}
    <div class="note" style="margin-top:8px"><span class="tag">3.1</span></div>${trace(r,"3.1")}
    <h3 style="font-size:14px;margin:18px 0 6px">这个案例想考什么</h3>
    <div class="note">${esc(r.note)}</div>`;
}
const want = decodeURIComponent(location.hash.slice(1));
const start = Math.max(0, D.rows.findIndex(r => r.id === want));
list(); detail(start);
el("ov").onchange = e => document.body.classList.toggle("noov", !e.target.checked);
</script></body></html>
"""

if __name__ == "__main__":
    main()
