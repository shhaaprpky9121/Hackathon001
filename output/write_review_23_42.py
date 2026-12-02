# -*- coding: utf-8 -*-
"""在台账中新增 10_初审_R021-R040：批量问题 + 逐条结论。只写初审意见，不动 01 表任何单元格。"""
import shutil
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
shutil.copy2(SRC, "/Users/s/Desktop/黑客松/shein/output/台账_初审前备份.xlsx")

wb = openpyxl.load_workbook(SRC)
if "10_初审_R021-R040" in wb.sheetnames:
    del wb["10_初审_R021-R040"]
ws = wb.create_sheet("10_初审_R021-R040")

THIN = Side(style="thin", color="BFBFBF")
BD = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
H_FILL = PatternFill("solid", fgColor="2E5C8A")
SECT = PatternFill("solid", fgColor="D9E2F3")
ZEBRA = PatternFill("solid", fgColor="F7F9FC")
RED = PatternFill("solid", fgColor="FCE6E6")
YEL = PatternFill("solid", fgColor="FFF6DC")
GRN = PatternFill("solid", fgColor="E8F5E9")

# ---------------- 标题 ----------------
ws.cell(1, 1, "10 初审记录 · 序号23–42（R021–R040，Excel 第25–44行）")
ws.merge_cells("A1:H1")
c = ws.cell(1, 1)
c.font = Font(name="微软雅黑", size=13, bold=True, color="FFFFFF")
c.fill = PatternFill("solid", fgColor="1F3864")
c.alignment = Alignment(horizontal="left", vertical="center")
ws.row_dimensions[1].height = 30

ws.cell(2, 1, "初审人：AI 起草 ｜ 日期：2026-12-02 ｜ 结论性质：初审意见，非 A 终审，01 表未做任何改动 ｜ "
              "依据：官方 01_规则包、规则口径补充说明、元数据字段字典、output.schema、验收细则")
ws.merge_cells("A2:H2")
c = ws.cell(2, 1)
c.font = Font(name="微软雅黑", size=9, italic=True, color="595959")
c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
ws.row_dimensions[2].height = 30

# ---------------- 汇总 ----------------
ws.cell(3, 1, "初审汇总：20 条 × 7 个检查点 = 140 项。原文一致 20/20 ✓；字段名合法 20/20 ✓；"
              "error/ambiguous 未混用 ✓。必改 3 条、建议改 8 条、通过 9 条；另有 5 个批量问题影响全部行。")
ws.merge_cells("A3:H3")
c = ws.cell(3, 1)
c.font = Font(name="微软雅黑", size=10, bold=True, color="833C00")
c.fill = YEL
c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
c.border = BD
ws.row_dimensions[3].height = 34

# ---------------- 批次一：批量问题 ----------------
r = 5
ws.cell(r, 1, "一、批量问题（改一处，20 行同时受益；建议先做这一组）")
ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
c = ws.cell(r, 1)
c.font = Font(name="微软雅黑", size=11, bold=True, color="1F3864")
c.fill = SECT
c.alignment = Alignment(horizontal="left", vertical="center")
ws.row_dimensions[r].height = 24

HDR1 = ["编号", "问题", "影响行", "依据（官方原文/协议）", "为什么是问题", "建议改法", "严重度", ""]
r += 1
for i, h in enumerate(HDR1[:-1], 1):
    c = ws.cell(r, i, h)
    c.font = Font(name="微软雅黑", size=9, bold=True, color="FFFFFF")
    c.fill = H_FILL
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = BD
ws.row_dimensions[r].height = 26

BATCH = [
    ("B1",
     "P 列末句「业务缺件、不可读和规则缺口按本条处理」",
     "20/20",
     "口径补充说明：「不可读与缺失：只有完整清晰检查范围内确认不存在，才认定字段缺失；不可读不等于缺失」；"
     "「下载失败：error，不是ambiguous」",
     "这句话字面可读成「缺件和不可读也按 error 处理」。一旦这样实现，本应判 ambiguous 的单元会变成 error——"
     "error 不计正确但仍占分母，等于白扣分；而且同时违反「error 只用于运行故障」这条铁律。",
     "整句删掉，替换为：「业务缺件与不可读不属 error；仅在完整清晰范围内确认不存在才判 reject，不可读按 ambiguous 处理」",
     "必改"),

    ("B2",
     "M 列 / O 列末尾混入「跨字段联动约束」",
     "R025 / R034 / R036（3 条）",
     "output.schema：not_applicable 必须配 label=pass 且 reason_code=rule_not_applicable；unknown 必须配 label=ambiguous",
     "「明确不适用统一输出 pass/not_applicable」是 applicability 分支的约束，不是 pass 条件。"
     "程序若按 M 列字面实现，输出会是 label=pass 但 applicability 未设成 not_applicable，A 分直接判错。"
     "O 列末尾同理，把 unknown 和 applicable 两种 ambiguous 混在一句里。",
     "从 M/O 列移出，单独写成「applicability 联动」一行；M 只保留纯业务条件（如「闭合空心圆且圆内无文字」）",
     "必改"),

    ("B3",
     "S 列自造用例编号 R0xx-T01 在 05 表并不存在",
     "20/20",
     "05_陷阱与对照组现有编号：E1-01 ~ E1-07、CG-01",
     "这是悬空引用，和上次 04!G 列「REG-01」是同一个毛病。S8 交叉自洽校验一跑就会报出来；"
     "更实际的问题是：这些用例从没被执行过，写进台账会让人误以为测过了。",
     "两条路选一：① 只保留指向 E1-0x 的引用（省 20 行工作量）；② 真要自造，就登记进 05 表并标「未执行」。建议 ①。",
     "必改"),

    ("B4",
     "T 列「建议纳入」不是可执行枚举，且 20 条全纳入",
     "20/20",
     "验收细则：对照组「全部成员合法且 label 和 applicability 均正确才得分」，即一组全对才给分",
     "「建议纳入」无法转成程序判断；20 条全纳入意味着要给 60 条规则都配对照组，"
     "而对照组是全对才得分、性价比最低的一项，和「最后再攻」的策略自相矛盾。",
     "改成 是/否 枚举。建议只有公开集有样例的 R021 / R026 / R035 标「是」，其余「否（暂不纳入）」",
     "建议改"),

    ("B5",
     "R022 的 80mm 与 B001 3.0 的 100mm 是两个独立阈值",
     "R022（1 条）",
     "R022 原文「package_longest_edge_mm 小于 80 时…」；B001 3.0 原文「包装最长边小于 100 毫米时…」",
     "两条规则都在讲「小包装可用附签」，但阈值不同。实现时若抽一个公共常量 SMALL_PKG_MM，"
     "必然把其中一条配错——这是 60 条规则里最容易踩的「看似同类、实则独立」陷阱。",
     "在 R022 的 K 列加一句：「本阈值仅属 R022，禁止与 B001 3.0 的 100mm 共用常量」",
     "建议改"),
]

r += 1
for row in BATCH:
    for i, v in enumerate(row, 1):
        c = ws.cell(r, i, v)
        c.font = Font(name="微软雅黑", size=9)
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
        c.border = BD
    sev = ws.cell(r, 7)
    sev.font = Font(name="微软雅黑", size=9, bold=True, color="9C0006" if row[6] == "必改" else "7F6000")
    sev.fill = RED if row[6] == "必改" else YEL
    sev.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[r].height = 92
    r += 1

# ---------------- 批次二：逐条 ----------------
r += 1
ws.cell(r, 1, "二、逐条结论（通过=可直接进 A 终审；建议改=口径可辩护但边界需 A 定；必改=会导致实现或判分错误）")
ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
c = ws.cell(r, 1)
c.font = Font(name="微软雅黑", size=11, bold=True, color="1F3864")
c.fill = SECT
c.alignment = Alignment(horizontal="left", vertical="center")
ws.row_dimensions[r].height = 24

HDR2 = ["序号", "规则", "规则名", "结论", "检查项", "具体问题", "依据", "建议"]
r += 1
for i, h in enumerate(HDR2, 1):
    c = ws.cell(r, i, h)
    c.font = Font(name="微软雅黑", size=9, bold=True, color="FFFFFF")
    c.fill = H_FILL
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = BD
ws.row_dimensions[r].height = 26

DETAIL = [
    (23, "R021", "型号与编号位于同一标签", "建议改", "三出口边界",
     "N 列写「完整范围明确缺少字段」→ reject。但 R021 原文只规定「两字段须位于同一标签」，没规定字段本身缺了怎么判；"
     "而「材料编号是否必备」是 R005 的职责。同一条缺陷被两条规则各判一次，隐藏集真值只会算一条。",
     "R021 原文；口径补充说明「未提交：规则明示缺件属于违规时按 reject」——R021 并未明示缺件",
     "A 确认后二选一：① 缺字段不在 R021 判，改为「无法确认同标签关系→ambiguous」；② 保留 reject 但在 Q 列写明这是推论"),

    (24, "R022", "小包装附签例外", "建议改", "阈值独立性 + 附签「固定」判定",
     "K 列 80mm 与 B001 3.0 的 100mm 极易被抽成公共常量（见 B5）。另外「固定附签」的「固定」怎么判，K 列没写。",
     "R022 与 B001 原文；口径补充说明「图中斜纹纸贴表示遮挡物，和细线形式的连接件区分」",
     "K 列加「禁止与 100mm 共用常量」；「固定」判定补引口径那句：斜纹纸贴=遮挡物、细线=连接件"),

    (25, "R023", "标签不得跨越开封断面", "建议改", "S5 语义缺口",
     "Q 列写「无」，但 K 列「切线只过标签空白边缘可接受」里的「空白边缘」没有定义——多大范围算空白？"
     "这一条在隐藏集上会出现「切线贴着文字边缘」的灰区。",
     "R023 原文「切线只穿过空白边缘可接受」；口径补充说明未定义「空白边缘」",
     "Q 列如实记：「空白边缘范围未定义；灰区按 ambiguous，不得自定容差」"),

    (26, "R024", "展示面上半区位置", "通过", "S4 三出口 + 适用性",
     "无。H 列 boilerplate 在这里是**对的**：原文明确「非标准正视图不足以判定比例时判 ambiguous」，"
     "即视图不标准仍 applicable、只是证据不足。O 列「仍 applicable」与此完全一致。",
     "口径补充说明第 1 条：「R024/R030 视图非标准…仍为 applicable；其证据不足可导致 ambiguous」",
     "无需改。可作为其他 12 条 boilerplate 的判据样板"),

    (27, "R025", "空心圆标志", "必改", "S4 三出口（M/O 混列）",
     "见 B2。M 列末尾混入 not_applicable→pass 的联动约束，O 列末尾混入 unknown/applicable 双出口。"
     "除该格式问题外，K/N 条件与原文完全对应。",
     "output.schema；口径补充说明第 1 条",
     "M 只留「闭合空心圆且圆内无文字」；联动约束移到单独一行"),

    (28, "R026", "三角点标志结构", "建议改", "S5 语义缺口",
     "Q 列写「无」。但原文没有触发条件（不像 R025 写了「申报使用圆标的包装」），"
     "若商品根本没申报三角点标，按 N 列「缺边框或点→reject」会误伤。",
     "R026 原文未给申报条件；元数据字段字典 declared_mark_type 存在但原文未引用它",
     "Q 列记：「未申报该标志时的处理未定义；不得自行扩展为 not_applicable」"),

    (29, "R027", "成对图标次序", "通过", "S4 三出口",
     "无。K 列「圆心 x<方心 x，严格左侧，相等不满足」与原文「上下排列但横坐标相同不符合」精确对应。",
     "R027 原文", "无需改"),

    (30, "R028", "颜色编码与声明匹配", "通过", "S4 + 字段名",
     "无。declared_color_version 与 image_color_mode 均在字段字典中；"
     "「黑白图→ambiguous」与原文一致；「其他取值未有映射时记录待澄清，不补颜色要求」处理得当。",
     "元数据字段字典（image_color_mode 明确「用于 R028」）；R028 原文",
     "无需改"),

    (31, "R029", "图标数量约束", "通过", "S4 三出口",
     "无。N 列第二条「局部已证明至少 4 个有效星形也可确认违规」是有效推断——局部见 4 已足以证伪「恰好 3」，"
     "与原文「主面未完整展示时不能认定数量满足」不矛盾（后者约束的是「认定满足」）。",
     "R029 原文；口径补充说明「同一图片可能包含多张独立标签，作废标记属于该张标签」",
     "无需改。建议在 N 列补半句「局部≥4 属已证实不满足，非推断」"),

    (32, "R030", "标志最小相对高度", "建议改", "S5 语义缺口",
     "Q 列写「无」，但 K 列要求「必须是同组对象」——「同组」由什么界定（同一标签？同一型号段落？）原文没说。",
     "R030 原文「同组型号文字字符高度」；字典未定义「同组」",
     "Q 列记：「『同组』范围未定义；无法确定同组关系按 ambiguous」"),

    (33, "R031", "固定警示完整出现", "通过", "S3 五要素",
     "无。K 列「六字完整，可字符间换行，缺字和同音替换不允许」逐项对应原文三种违规。",
     "R031 原文", "无需改"),

    (34, "R032", "限制性文案不得自相矛盾", "通过", "S4 三出口",
     "无。K 列「两句不能并存，字号不决定优先级」与原文「不以字号大小决定优先级」精确对应。",
     "R032 原文", "无需改"),

    (35, "R033", "步骤顺序明确", "通过", "S3 五要素",
     "无。K 列把三步内容、编号、次序三要素都固定下来，N 列覆盖「缺步骤/重号/颠倒/动作错误」四种违规。",
     "R033 原文", "无需改"),

    (36, "R034", "例外场景说明", "必改", "S4 三出口（M/O 混列）",
     "见 B2。另外 H 列用 can_disassemble_in_storage 作触发条件是对的，该字段确在字典 scenario 声明值中。",
     "output.schema；元数据字段字典 §3 scenario 声明值",
     "同 B2；H 列无需改"),

    (37, "R035", "语言声明与关键句一致", "建议改", "S3 适用条件表述",
     "H 列写 boilerplate（applicability=applicable），O 列才提到 language_mode。两处不一致："
     "按口径，language_mode 是「检查参数」不决定适用性，所以永远 applicable——这个结论对，但 H 列没说出来，"
     "实现的人容易误设成 unknown。",
     "口径补充说明第 1 条：「规则已适用而某个字段、参数不可确认时，仍为 applicable」；字典 language_mode 存在",
     "H 列补一句：「language_mode 为检查参数，不决定适用性；其缺失或未支持取值按 ambiguous，不设 unknown」"),

    (38, "R036", "否定词完整保留", "必改", "S5 语义缺口（触发条件无字段承载）",
     "H 列写「任务明确需要『请勿倒置』的包装时 applicable」，但字典 §3 scenario 声明值只有 "
     "can_disassemble_in_storage / one_item_per_use / declared_mark_type / declared_color_version / declared_state，"
     "**没有任何字段表示「是否需要请勿倒置」**。结果：这个条件永远取不到值 → 永远 unknown → 永远 ambiguous，"
     "该规则在隐藏集上等于放弃。Q 列却写「无」。",
     "元数据字段字典 §3（scenario 声明值清单）；§3 末「某条规则需要的场景条件未提供时，记录缺失条件；"
     "不得依靠真实行业常识补成新要求」",
     "Q 列必须如实记：「触发条件无元数据字段承载；缺失时只能 unknown/ambiguous，不得按常识补」；"
     "同时建议去答疑确认是否有未公开字段"),

    (39, "R037", "容量单位换算一致", "通过", "S4 + 数值口径",
     "无。K 列「只允许 1L=1000mL，换算后精确相等，无额外误差」与原文完全一致，且没有擅自放宽容差。",
     "R037 原文", "无需改"),

    (40, "R038", "净重不大于总重", "通过", "S4 + 数值口径",
     "无。K 列「两值>0，净重≤总重，只允许 g/kg 按 1000 换算」三项齐全，边界（净重=总重通过）也写对了。",
     "R038 原文", "无需改"),

    (41, "R039", "范围包含申报值", "建议改", "S4 三出口（自增条件）",
     "N 列把「区间倒置」列为 reject，但原文只规定「区间须包含申报值、端点可等、只允许 cm/mm×10」，"
     "没规定下限>上限时怎么判。这是自增条件。",
     "R039 原文；口径补充说明未涉及区间倒置",
     "二选一：① 移出 N，记入 Q 列「区间倒置未定义」；② 若坚持 reject，需 A 签字确认这是推论"),

    (42, "R040", "部件比例总和", "建议改", "S4 三出口边界（不可读≠缺失）",
     "O 列「某项被遮挡不可读」与 N 列「完整范围确认某项缺失」相邻，但没写「不可读不等于缺失」。"
     "实现时容易把「看不清」当成「没有」，直接判 reject——这正是口径里点名禁止的。",
     "口径补充说明「不可读与缺失：不可读不等于缺失」；R040 原文「不允许把缺失值当作零」",
     "O 列补一句：「不可读→ambiguous；仅完整清晰范围确认某项不存在才按缺失处理」"),
]

r += 1
for row in DETAIL:
    for i, v in enumerate(row, 1):
        c = ws.cell(r, i, v)
        c.font = Font(name="微软雅黑", size=9)
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
        c.border = BD
    v = ws.cell(r, 4)
    v.font = Font(name="微软雅黑", size=9, bold=True,
                 color={"通过": "1E7A3C", "建议改": "7F6000", "必改": "9C0006"}[row[3]])
    v.fill = {"通过": GRN, "建议改": YEL, "必改": RED}[row[3]]
    v.alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(r, 1).alignment = Alignment(horizontal="center", vertical="center")
    ws.cell(r, 2).alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[r].height = 76
    r += 1

# ---------------- 结尾：下一步 ----------------
r += 1
ws.cell(r, 1, "三、建议的下一步（按性价比排序）")
ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
c = ws.cell(r, 1)
c.font = Font(name="微软雅黑", size=11, bold=True, color="1F3864")
c.fill = SECT
c.alignment = Alignment(horizontal="left", vertical="center")

NEXT = [
    ("1", "先做 B1", "改 P 列一句话，20 行同时受益，且直接关系到 error 与 ambiguous 的分离——这是 A/U/Q 的地基。"),
    ("2", "再做 B2", "3 条规则的 M/O 混列。不修的话这 3 条在上线时必然输出非法记录。"),
    ("3", "然后 B3、B4", "S 列改指 E1-0x、T 列改 是/否。纯格式，半小时能完。"),
    ("4", "最后 A 逐条定 8 条「建议改」", "R021 缺字段、R039 区间倒置、R030「同组」、R023「空白边缘」这四处需要人拍板，我给的是两条路，选哪条要 A 签字。"),
    ("5", "R036 去答疑", "它是本轮唯一「触发条件根本没有字段承载」的规则，不确认就只能在隐藏集上放弃这一条。"),
]
for code, what, why in NEXT:
    r += 1
    ws.cell(r, 1, code)
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=3)
    ws.cell(r, 2, what)
    ws.merge_cells(start_row=r, start_column=4, end_row=r, end_column=8)
    ws.cell(r, 4, why)
    for i in (1, 2, 4):
        c = ws.cell(r, i)
        c.font = Font(name="微软雅黑", size=9, bold=(i == 2))
        c.alignment = Alignment(vertical="center", wrap_text=True, horizontal="left")
        c.border = BD
    ws.row_dimensions[r].height = 34

for col, w in {"A": 7, "B": 11, "C": 20, "D": 10, "E": 17, "F": 50, "G": 34, "H": 40}.items():
    ws.column_dimensions[col].width = w
ws.freeze_panes = "A6"

# ---------- 07 表登记 ----------
ws07 = wb["07_本次核对说明"]
last = ws07.max_row + 1
for ci, v in enumerate(["初审 R021–R040",
                        "新增 10_初审_R021-R040：5 个批量问题 + 20 条逐条结论（必改3/建议改8/通过9）；01 表未改动",
                        "依据：规则口径补充说明、元数据字段字典、output.schema、验收细则",
                        "待 A 就 8 条「建议改」拍板"], 1):
    c = ws07.cell(last, ci, v)
    c.font = Font(name="微软雅黑", size=9)
    c.alignment = Alignment(vertical="top", wrap_text=True)

wb.save(SRC)
print("已保存，工作表:", len(wb.sheetnames), wb.sheetnames[-2:])
