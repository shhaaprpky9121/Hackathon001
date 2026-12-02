# -*- coding: utf-8 -*-
"""
为《规则台账_62行判定口径补全.xlsx》补两样东西：
1) 03_SOP步骤：由 12 行扩到 62 版 × 6 步 = 372 行骨架
   —— 机械步骤写实，判断步骤全部"指针引用"01 表已起草的 H–R，不复制判断、不新造口径
2) 09_台账审核流程：11 阶段审核流程表（谁做/检查点/产出/退回条件）
原文件先备份，其余工作表一律不动。
"""
import shutil
from copy import copy

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/规则台账_62行判定口径补全.bak.xlsx"

shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

wb = openpyxl.load_workbook(SRC)

# ---------- 读 01_规则台账，取出每版规则的 12 个口径列 ----------
ws01 = wb["01_规则台账"]
COLS = {
    "material": 7,   # G 适用对象(材料类型)
    "app": 8,        # H 适用条件
    "fields": 9,     # I 判定字段
    "source": 10,    # J 取值来源约定
    "thr": 11,       # K 阈值与边界语义
    "conflict": 12,  # L 冲突与例外
    "pass": 13,      # M
    "reject": 14,    # N
    "amb": 15,       # O
    "err": 16,       # P
    "gap": 17,       # Q 语义缺口
    "evid": 18,      # R 证据要求
}
rules = []
for r in range(3, ws01.max_row + 1):
    rid = ws01.cell(r, 2).value
    if not rid:
        continue
    rules.append({
        "row": r,
        "id": str(rid).strip(),
        "ver": str(ws01.cell(r, 3).value).strip(),
        "short": ws01.cell(r, 4).value,
        **{k: (ws01.cell(r, c).value or "") for k, c in COLS.items()},
    })
print("读到规则版本数:", len(rules))

# ---------- 生成 6 步 ----------
def steps_for(x):
    r = x["row"]
    mate = str(x["material"]).strip() or "见 01_规则台账!G%d" % r
    return [
        {
            "name": "材料清点",
            "input": "%s（清单见 01_规则台账!G%d）" % (mate, r),
            "act": "确认本规则所需材料在申报包中齐全、可打开、页数正确；本步只清点，不解读内容",
            "out": "材料清单（material_id + page_index + 材料角色）",
            "fail": "缺件 / 打不开 / 页数与清单不符 → execution_status=error、label=null、error_code 非空",
            "write": "execution_status / error_code",
            "note": "【机械】先判运行状态再做业务判断；error 不得写成 ambiguous",
            "state": "机械填充",
        },
        {
            "name": "适用性判定",
            "input": "01_规则台账!H%d（适用条件）" % r,
            "act": "按 01!H%d 的适用条件逐项比对 metadata；本步只回答「这条规则管不管这件商品」，不判证据是否充分" % r,
            "out": "适用性判定记录：命中的条件项 + 取值来源字段",
            "fail": "明确不满足 → not_applicable + label=pass + reason_code=rule_not_applicable；"
                    "条件无法取值 → unknown + label=ambiguous",
            "write": "applicability / label / reason_code",
            "note": "【引用口径 H】unknown 仅指判断不了是否适用；适用但证据不足是 S05 的 ambiguous，两者不得混",
            "state": "引用口径(H)",
        },
        {
            "name": "事实取值",
            "input": "01!I%d（判定字段）+ 01!J%d（取值来源）" % (r, r),
            "act": "按 I 列列出的字段逐项取值；来源按 J 列优先序：申报值 > OCR 识别值；缺申报值才退 OCR，并注明来源",
            "out": "evidence 条目：material_id + page_index + fact + bbox（0–1 归一化）",
            "fail": "取值缺失 → 记为未知，不推算；尺寸禁像素反推、日期禁系统时间、页面印刷日期不得代替 review_date",
            "write": "evidence.material_id / page_index / fact / bbox / rule_quote",
            "note": "【引用口径 I、J】rule_quote 必须逐字取原文，不改写；bbox 用归一化坐标，不用像素",
            "state": "引用口径(I/J)",
        },
        {
            "name": "冲突与例外校验",
            "input": "01!L%d（冲突与例外）" % r,
            "act": "比对是否存在 L 列所列冲突/例外；命中则按例外结论走，本步顺序在阈值比较之前",
            "out": "命中的例外条款编号 + 原文片段",
            "fail": "条款本身含糊 → 如实归 ambiguous；不得自行发明优先级或补细则",
            "write": "label / reason_code",
            "note": "【引用口径 L】R059（同级冲突无优先级）、R060（“较小”无范围）属语义缺口，禁止自补阈值",
            "state": "引用口径(L)",
        },
        {
            "name": "判定与阈值比较",
            "input": "01!K%d（阈值与边界）+ 01!M%d / N%d / O%d（三出口条件）" % (r, r, r, r),
            "act": "按 K 列阈值与边界语义比较，按 M/N/O 三出口归类；严格小于/大于要单独构造等号边界用例",
            "out": "比较过程记录：读数、阈值、比较符、结果",
            "fail": "影响结论的未知 → ambiguous；已证实不满足 → reject；全部满足 → pass；运行故障回 S01 记 error",
            "write": "label / reason / reason_code",
            "note": "【引用口径 K/M/N/O·核心待确认】判定链固定：适用性→冲突例外→已证实不满足→影响结论的未知→全部满足",
            "state": "引用口径(K/M/N/O)",
        },
        {
            "name": "输出与证据固化",
            "input": "S05 结论 + 证据区域",
            "act": "按 output.schema 校验 13 个必填字段、枚举合法性、evidence 非空、artifact_version 取 manifest 实际值",
            "out": "一条合法 predictions.jsonl 记录",
            "fail": "字段缺失 / 枚举越界 / 版本不符 → 该条判 invalid 并回退修复，不得提交",
            "write": "全部 13 个必填字段",
            "note": "【机械】没有证据的结论视为无效；trace_id 必须能回查到本次运行",
            "state": "机械填充",
        },
    ]

# ---------- 写入 03_SOP步骤 ----------
ws03 = wb["03_SOP步骤"]
START = 15  # 原表 12 行数据到第 14 行结束

# 骨架状态列（J）
hdr_src = ws03.cell(2, 9)
j = ws03.cell(2, 10, "骨架状态")
j.font = copy(hdr_src.font)
j.fill = copy(hdr_src.fill)
j.border = copy(hdr_src.border)
j.alignment = copy(hdr_src.alignment)

# 原有 12 行的 J 列也补状态（A 已复审过的两版）
for rr in range(3, 15):
    c = ws03.cell(rr, 10, "已确认（A 已过）")
    for col in (1, 2, 3, 8):
        pass
    src = ws03.cell(rr, 9)
    c.font = copy(src.font)
    c.border = copy(src.border)
    c.alignment = copy(src.alignment)

src_style_row = 3
n = 0
for x in rules:
    # B001 两版已有人工写的 6 步，不覆盖
    if x["id"] == "B001":
        continue
    for i, s in enumerate(steps_for(x), 1):
        rr = START + n
        vals = [
            "%s-v%s" % (x["id"], x["ver"]),
            "%s-v%s-S%02d" % (x["id"], x["ver"], i),
            s["name"],
            s["input"],
            s["act"],
            s["out"],
            s["fail"],
            s["write"],
            s["note"],
            s["state"],
        ]
        for ci, v in enumerate(vals, 1):
            c = ws03.cell(rr, ci, v)
            src = ws03.cell(src_style_row, ci)
            c.font = copy(src.font)
            c.border = copy(src.border)
            c.alignment = copy(src.alignment)
        n += 1

print("新增 SOP 行数:", n, "-> 数据末行", START + n - 1)

# 列宽
widths = {"A": 14, "B": 20, "C": 18, "D": 40, "E": 58, "F": 34, "G": 52, "H": 30, "I": 46, "J": 18}
for col, w in widths.items():
    ws03.column_dimensions[col].width = w

# 去掉骨架区的自动换行溢出观感：保持 wrap
for rr in range(3, START + n):
    for ci in range(1, 11):
        c = ws03.cell(rr, ci)
        al = copy(c.alignment)
        c.alignment = Alignment(wrap_text=True, vertical="top", horizontal=al.horizontal)

# ---------- 09_台账审核流程 ----------
if "09_台账审核流程" in wb.sheetnames:
    del wb["09_台账审核流程"]
ws = wb.create_sheet("09_台账审核流程")

TITLE = ("09 台账审核流程（11 个阶段；每一阶段有明确检查点和退回条件，"
         "顺序不可颠倒：口径没定就不展开 SOP，SOP 没展开就不进终审）")

HEAD = ["阶段", "谁", "输入", "做什么", "检查点（不满足即退回）", "产出", "退回后怎么办"]

ROWS = [
    ["S1 冻结契约", "A 主持，全员",
     "官方 02_协议与评分 + 本簿 02_字段口径",
     "确认 26 列列名不再改、13 个输出字段与枚举按 02 表、五命令 CLI 签名冻结，三人签字",
     "列名/字段名/枚举与官方 schema 完全一致；CLI 参数与官方文档逐字一致；hash 算法用官方 artifact_hash.py",
     "签字版契约（贴进 06 表首轮备注）", "任何人发现字段名或枚举要改，立即停手回 S1，改动成本会翻倍"],

    ["S2 原文校验", "脚本跑，A 抽查",
     "01_规则包（B001 两版 JSON + 进阶规则60条.jsonl）",
     "把 E 列 62 行规则原文与规则包逐字 diff（含标点、全半角、空格）",
     "62/62 完全一致；有任一字差异即视为改写，必须还原为原文",
     "原文一致性报告（差异清单为空）", "改写过的原文不能“顺手修正”，只能整段重贴"],

    ["S3 五要素起草", "AI 起草，A 复核",
     "规则原文 + 规则总则 + 规则口径补充说明",
     "起草 H 适用条件 / I 判定字段 / J 取值来源 / K 阈值边界 / L 冲突例外",
     "每条五要素齐全；阈值必须是原文出现过的数字；原文没给阈值的一律写“未定义，不得自补”",
     "H–L 列草稿（已填，见 01 表）", "缺要素的规则标“待澄清”，不得用常识补齐"],

    ["S4 三出口定稿", "A",
     "H–L 草稿 + 判定优先级链",
     "定 M pass / N reject / O ambiguous / P error 四组条件，确认互斥且穷尽",
     "三出口互不重叠、覆盖全部情形；not_applicable 必配 pass + rule_not_applicable；unknown 必配 ambiguous；"
     "error 必为 label=null 且 error_code 非空",
     "M–P 列定稿", "出现“既可能 pass 又可能 reject”的条目，说明条件没写严，退回 S3"],

    ["S5 缺口标注", "A",
     "Q 语义缺口列 + 05 表 E1-07",
     "逐条判断规则是否留有语义缺口（未定义阈值、未给优先级、范围不明）",
     "有缺口的必须原样写明“未定义，不得自补阈值”；R059/R060 必须标注；不得借 B001 的 80/100mm",
     "Q 列定稿", "把缺口当正常规则处理的，一律退回重标"],

    ["S6 证据要求", "A",
     "R 证据要求列 + 元数据字段字典",
     "把每条规则的证据要求写成可执行结构：material_id / page_index / fact / bbox",
     "每条都能落到具体材料角色与页码规则；bbox 明确为 0–1 归一化；无“看图判断”这类不可验证表述",
     "R 列定稿", "证据要求写成“看图片是否合规”的，退回改写为可核对的字段"],

    ["S7 SOP 展开", "骨架已生成，A 逐版确认",
     "01 表 H–R + 03 表骨架（62 版 × 6 步）",
     "确认每版 6 步：材料清点→适用性→事实取值→冲突例外→判定比较→输出固化；核对每步的失败分支与写回字段",
     "每版 6 步不缺；步骤编号唯一；每步都有失败分支和写回字段；判断内容与 01!H–R 一致，不出现两套口径",
     "03 表 372 行骨架 → A 确认后转“已确认”", "SOP 与 01 表口径打架时，以 01 表为准并回改 SOP"],

    ["S8 交叉自洽校验", "脚本跑，A 看报告",
     "01 / 03 / 04 / 05 四张表",
     "检查同一事实在四张表里是否一致：阈值、例外、版本差异、期望结论、陷阱用例编号",
     "同一阈值在 01!K、04!C/D、03!S05 三处数值相同；04 的版本差异条数与 change_note 一致；05 引用的用例编号真实存在",
     "自洽性报告（差异清单）", "以官方原文为准回改，不以“后写的那个”为准"],

    ["S9 A 终审签字", "A",
     "全部定稿列 + 06_复核签收",
     "逐条签 X 列（结论/意见/日期），把本轮提交数、通过数、退回数、主要问题记进 06 表",
     "62 行 X 列全部有签署；退回项写明改了哪格、为什么改；06 表本轮记录完整",
     "签署完成的台账（答辩时的“真的审过”证据）", "未签字的行不得进入 build"],

    ["S10 运行时回填", "B",
     "build / infer / evaluate 的实际产物",
     "回填 Y artifact_version 与官方台账那 8 列（build_status、artifact_sha256、trace_path、build_seconds 等）",
     "Y 列与 artifact_manifest.json 中该规则版本的实际值逐字一致；哈希由工具算出，不得手写；准确率由 evaluate 产出",
     "可追溯的台账（每条规则都能回到产物与运行轨迹）", "手写或猜的版本号一律视为造假，必须用工具回填"],

    ["S11 冻结归档", "A + B",
     "终审后台账 + 产物目录",
     "算一次台账与产物目录的哈希，记入 06 表作为本轮基线；之后任何改动都要走迭代流程",
     "基线哈希已记录；改动前后能对比；能回滚到该基线",
     "基线快照（哈希 + 日期 + 负责人）", "没有基线的“改好了”无法证明，也无法回滚"],
]

# 标题
ws.cell(1, 1, TITLE)
ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(HEAD))
t = ws.cell(1, 1)
t.font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
t.fill = PatternFill("solid", fgColor="1F3864")
t.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
ws.row_dimensions[1].height = 42

# 表头
thin = Side(style="thin", color="BFBFBF")
border = Border(left=thin, right=thin, top=thin, bottom=thin)
for ci, h in enumerate(HEAD, 1):
    c = ws.cell(2, ci, h)
    c.font = Font(name="微软雅黑", size=10, bold=True, color="FFFFFF")
    c.fill = PatternFill("solid", fgColor="2E5C8A")
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = border
ws.row_dimensions[2].height = 30

for ri, row in enumerate(ROWS, 3):
    for ci, v in enumerate(row, 1):
        c = ws.cell(ri, ci, v)
        c.font = Font(name="微软雅黑", size=9, bold=(ci == 1))
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
        c.border = border
        if ri % 2 == 1:
            c.fill = PatternFill("solid", fgColor="F4F7FB")
    ws.row_dimensions[ri].height = 62

for col, w in {"A": 14, "B": 16, "C": 24, "D": 40, "E": 52, "F": 26, "G": 32}.items():
    ws.column_dimensions[col].width = w
ws.freeze_panes = "A3"

# ---------- 07 表补一行说明 ----------
ws07 = wb["07_本次核对说明"]
last = ws07.max_row + 1
while last > 3 and all(ws07.cell(last - 1, c).value in (None, "") for c in range(1, 5)):
    last -= 1
notes = [
    "补 SOP 骨架",
    "03_SOP步骤 由 12 行扩至 372 行（62 版 × 6 步），新增 J 列“骨架状态”；判断内容全部指针引用 01!H–R，未复制、未新造口径",
    "依据：SOP与建设policy空模板.json 的 sop 结构（applicability/facts_to_check/evidence_requirements/decision_order/label_conditions）",
    "B001 两版保留 A 已确认的 6 步原文，未被覆盖",
]
for ci, v in enumerate(notes, 1):
    c = ws07.cell(last, ci, v)
    c.font = Font(name="微软雅黑", size=9)
    c.alignment = Alignment(vertical="top", wrap_text=True)

wb.save(SRC)
print("已保存:", SRC)
print("工作表:", wb.sheetnames)
