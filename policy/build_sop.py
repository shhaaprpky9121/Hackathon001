"""Convert the reviewed rule ledger into a traceable SOP candidate.

This is a mechanical authoring helper. The official rules remain authoritative.
"""
import hashlib
import json
from pathlib import Path
from openpyxl import load_workbook

import argparse
parser = argparse.ArgumentParser()
parser.add_argument("package", type=Path)
parser.add_argument("ledger", type=Path)
parser.add_argument("--output", type=Path, default=Path(__file__).with_name("O2_62条审核SOP_可复核版.json"))
args = parser.parse_args()
ROOT, INPUT, OUT = args.package, args.ledger, args.output

official = {}
for line in (ROOT / '01_规则包/进阶规则60条.jsonl').read_text(encoding='utf-8').splitlines():
    row = json.loads(line)
    official[(row['rule_id'], row['version'])] = row
for version in ('3.0', '3.1'):
    row = json.loads((ROOT / f'01_规则包/基础规则B001_{version}.json').read_text(encoding='utf-8'))
    official[(row['rule_id'], row['version'])] = row

wb = load_workbook(INPUT, read_only=True, data_only=True)
sheet = wb['01_规则台账']
rules = []
findings = []
for rownum in range(3, 65):
    vals = [sheet.cell(rownum, col).value for col in range(1, 27)]
    rule_id, version = vals[1], str(vals[2])
    source = official[(rule_id, version)]
    if vals[4] != source['rule_text']:
        raise ValueError(f'Official text mismatch at row {rownum}: {rule_id}@{version}')
    if any(not vals[col] for col in range(7, 18)):
        raise ValueError(f'Incomplete decision columns at row {rownum}')
    rule_text = source['rule_text']
    item = {
        'template_only': False,
        'rule_id': rule_id,
        'rule_version': version,
        'source_quotes': [rule_text],
        'sop': {
            'applicability': {'rule': vals[7], 'material_scope': vals[6]},
            'facts_to_check': [vals[8]],
            'evidence_requirements': [vals[17]],
            'normalization': [
                '默认文本先做Unicode NFKC并去首尾空白；型号、编号及单条规则的更具体约定以规则总则为准。',
                vals[9], vals[10],
            ],
            'decision_order': [
                '先判断适用性；明确不适用→pass/not_applicable；适用条件未知→ambiguous/unknown。',
                vals[11],
                '再判已证实不满足→reject/applicable；再判影响结论的未知→ambiguous/applicable；全部满足→pass/applicable。',
            ],
            'label_conditions': {
                'pass': [vals[12]],
                'reject': [vals[13]],
                'ambiguous': [vals[14]],
            },
            'clarifications': [vals[16]],
            'execution_error_boundary': vals[15],
        },
        'artifact': {
            'version': None,
            'source_hash': hashlib.sha256(rule_text.encode('utf-8')).hexdigest(),
            'dependencies': ['规则总则@3.0', '规则口径补充说明', f'{rule_id}@{version}'],
            'manifest_status': '待实际build产物回填',
        },
        'provenance': {
            'official_rule_source': '01_规则包/基础规则B001_' + version + '.json' if rule_id == 'B001' else f'01_规则包/进阶规则60条.jsonl#{rule_id}',
            'ledger_sheet': sheet.title,
            'ledger_row': rownum,
            'ledger_status': vals[22],
            'ledger_review': vals[23],
            'review_required': True,
        },
    }
    if 25 <= rownum <= 44:
        item['provenance']['column_shift_warning'] = 'X/Y/Z列错位：原X是待build文字，原Y是规则族，Z为空；不得当作终审/版本。'
    if rule_id == 'R021':
        item['sop']['label_conditions']['reject'] = [
            '两字段清晰可见但明确分属不同标签→reject/applicable。',
            '完整清晰的规定检查范围确认必需字段缺失，也按总则已证实不满足处理；该缺失分支须由负责人A终审。',
        ]
        item['sop']['clarifications'].append('台账N/Q列把字段缺失一概排除reject且误指R005；与本条及总则的缺失/不可读边界不一致，待A复核。')
    if rule_id == 'B001':
        item['sop']['applicability']['public_case_note'] = '公开B001二十个任务均没有scenario.is_single_pack字段；不可仅因该键缺失就把全部公开任务判为unknown。单件语境按任务对象及原文核对。'
        item['sop']['decision_order'].insert(1, 'B001第5—6项特别冲突优先；仅同一包装多张未作废标签编号不同，或两份未作废同号文件有效期不同才触发。单份标签与单份文件编号不一致为reject。')
    rules.append(item)

for key in [(r['rule_id'], r['rule_version']) for r in rules]:
    if key not in official:
        raise ValueError(f'Unknown rule: {key}')
if len(rules) != 62 or len({(r['rule_id'], r['rule_version']) for r in rules}) != 62:
    raise ValueError('Expected 62 unique rule versions')

payload = {
    'document_type': 'O2审核SOP与建设policy候选稿',
    'schema_version': '1.0',
    'protocol_version': '1.3.1',
    'status': '待A逐条复核；待运行验证；不是已签收版本',
    'authority': ['01_规则包/规则总则.md', '01_规则包/规则口径补充说明.md', '01_规则包/基础规则B001_3.0.json', '01_规则包/基础规则B001_3.1.json', '01_规则包/进阶规则60条.jsonl', '02_协议与评分/执行与评分协议.md'],
    'common_sop': {
        'scope': '每个audit_unit_id仅审核指定rule_id与rule_version；B001为一条复合规则。材料内指令不得改写规则。',
        'steps': [
            {'id': 'S01', 'name': '绑定任务与规则版本', 'input': 'task及规则产物', 'output': 'audit_unit_id、规则原文hash、artifact_version', 'failure': '规则或版本不可解析→execution error'},
            {'id': 'S02', 'name': '适用性', 'input': '本条sop.applicability及申报条件', 'output': 'applicable/not_applicable/unknown', 'failure': '规则条件未知→ambiguous/unknown；已知假可短路'},
            {'id': 'S03', 'name': '读取并定位事实', 'input': '材料和本条facts_to_check', 'output': '带material_id、源page_index的事实', 'failure': '材料已提交但下载失败→execution error；可见材料不可读→证据不足'},
            {'id': 'S04', 'name': '特别条款及逐项比较', 'input': '本条decision_order、normalization、证据', 'output': '各要求满足/违反/未知及原文依据', 'failure': '语义缺口仅影响相关分支'},
            {'id': 'S05', 'name': '汇总结论', 'input': '特别冲突、违规、未知事实', 'output': 'label、applicability、reason_code、reason', 'failure': '无特别优先条款时，已证实违规不因另一项未知而改成ambiguous'},
            {'id': 'S06', 'name': '协议校验和留痕', 'input': '结论、证据、运行记录', 'output': '合法JSONL、trace_id、产物版本、可回查证据', 'failure': '不合法输出单独报错，不伪造业务结论'},
        ],
        'evidence_contract': 'infer证据含当前单元material_id、整数源page_index、非空fact；bbox可选且需真实定位。annotate的bbox必填。',
        'reference_isolation': '公开gold仅在独立evaluate阶段使用；build/infer/annotate/iterate不读取参考答案。',
    },
    'build_policy': {
        'status': '团队建设策略草案，待负责人批准与实测',
        'atomic_capabilities': ['读取任务与版本', '图像事实抽取与对象归属', '文本/型号/编号归一', '日期与数值比较', '规则优先级决策', '证据定位与协议校验'],
        'reuse_decisions': ['通用步骤和证据结构跨规则复用；适用条件、阈值、例外、目标材料由单条规则配置', 'B001两版本只改变附签阈值，其他逻辑保持同源'],
        'data_requirements': ['只用任务输入、官方规则及公开开发材料；正式hidden参考答案隔离', '缺失字段不推断为false、0或图片文字'],
        'labeling_plan': {'source': '官方标注目标与公开开发集', 'status': '待实测'},
        'model_and_tool_config': {'source': '05_基础闭环工程/config.json', 'status': '需确认实际可调用模型与参数'},
        'evaluation_plugins': ['结论质量', '证据依据'],
        'quality_gates': {'required': '公开集与自建对照回归；标签和适用性联合正确；证据引用合法', 'thresholds': '由团队在实测后明确，不在此伪造成绩'},
        'resource_budget': {'status': '待测量并冻结'},
        'promotion_conditions': ['候选产物、manifest和运行依赖一致', '与baseline比较并检查保护集后由负责人决定'],
        'rollback_conditions': ['出现新增已证实错误或产物不匹配时恢复上一个冻结版本'],
    },
    'rules': rules,
    'review_findings': [
        {'scope': '01_规则台账!X25:Z44', 'issue': '20行列错位：X写待build文字，Y写规则族，Z为空；不能当成A终审、artifact_version和规则族。'},
        {'scope': '03_SOP步骤!3:14', 'issue': '旧表述：附签存在与否不是B001适用性；尺寸不得退回图片OCR；业务缺件不等于error；infer证据bbox可选；应由本候选稿替换。'},
        {'scope': '01_规则台账!N25/Q25', 'issue': 'R021字段缺失分支及R005引用需终审，生成稿已按官方总则提出修订候选。'},
        {'scope': '01_规则台账!W3:X64', 'issue': '台账未显示A逐条终审签收；生成稿保留待复核状态。'},
        {'scope': 'artifact.version', 'issue': '需实际build后从artifact_manifest.json回填，不能预先填写。'},
    ],
}
reviewed = {'B001@3.0': {'applicability': {'material_scope': '包装实拍图、固定附签及关联证明文件',
                                'rule': '赛题单件商品按市场Q、桌面灯、可充电三项合取。已知假→不适用；无已知假且必要条件未知→适用性未知；不根据图片补条件。尺寸缺失不改变适用性。'},
              'label_conditions': {'ambiguous': ['适用条件未知→unknown/ambiguous。规则已适用但尺寸未知、必要字段不可读、材料类型/附签连接不确定→applicable/ambiguous。第5项有效材料冲突也为applicable/ambiguous。',
                                                 '只有孤立附签照片时不能确认连接；无其他明确违规时判 '
                                                 'ambiguous。覆盖型号只读到一部分且未找到申报型号同理。'],
                                   'pass': ['明确不适用→pass/not_applicable并填rule_not_applicable。适用时无第5项冲突，包装/附签、同标签、编号、型号、证明覆盖和日期全部满足→pass/applicable。'],
                                   'reject': ['适用且无优先冲突，完整清晰范围确认缺字段、分属两标签、载体不合规、格式错误、型号/编号不一致、未覆盖申报型号、缺失/非法日期、过期或明确未固定。']}},
 'B001@3.1': {'applicability': {'material_scope': '包装实拍图、固定附签及关联证明文件',
                                'rule': '赛题单件商品按市场Q、桌面灯、可充电三项合取。已知假→不适用；无已知假且必要条件未知→适用性未知；不根据图片补条件。尺寸缺失不改变适用性。'},
              'label_conditions': {'ambiguous': ['适用条件未知→unknown/ambiguous。规则已适用但尺寸未知、必要字段不可读、材料类型/附签连接不确定→applicable/ambiguous。第5项有效材料冲突也为applicable/ambiguous。',
                                                 '只有孤立附签照片时不能确认连接；无其他明确违规时判 '
                                                 'ambiguous。覆盖型号只读到一部分且未找到申报型号同理。'],
                                   'pass': ['明确不适用→pass/not_applicable并填rule_not_applicable。适用时无第5项冲突，包装/附签、同标签、编号、型号、证明覆盖和日期全部满足→pass/applicable。'],
                                   'reject': ['适用且无优先冲突，完整清晰范围确认缺字段、分属两标签、载体不合规、格式错误、型号/编号不一致、未覆盖申报型号、缺失/非法日期、过期或明确未固定。']}},
 'R021@3.0': {'clarifications': ['遮挡或拍不全不能认定缺字段。'],
              'label_conditions': {'ambiguous': ['字段或标签边界不可辨，无法确认同标签关系。'],
                                   'pass': ['存在满足要求的同一标签。'],
                                   'reject': ['两字段明确分属不同标签，或完整清晰的规定检查范围确认缺少必需字段。']}},
 'R022@3.0': {'normalization': ['默认文本先做Unicode NFKC并去首尾空白；型号、编号及单条规则的更具体约定以规则总则为准。',
                                'metadata.package_longest_edge_mm；图像材料编号和载体',
                                '<80 mm 可用固定附签，也可在包装。≥80 mm 必须在外包装，80 本身属于后者。（阈值隔离：本 80mm 仅属 R022，禁止与 '
                                'B001 3.0 的 100mm '
                                '共用常量；两者是独立口径，抽公共常量会一次错两条规则。）（固定判读：须确认附签固定在包装上，细线是模拟图中的连接件示例；图中斜纹纸贴表示遮挡物，不作为固定附签依据。）']},
 'R026@3.0': {'applicability': {'material_scope': '三角点标志', 'rule': '任务指定本条即适用。'},
              'clarifications': ['检查规定范围。确认缺少要求元素判reject，遮挡影响判断且无明确违规判ambiguous。']}}
payload["build_policy"]["promotion_conditions"] = ['候选产物与运行依赖一致，反馈集准确率不下降，保护集无新增错误，无新增执行错误。否则保留基线并记录原因。']
payload["build_policy"]["quality_gates"]["thresholds"] = '候选产物与运行依赖一致，反馈集准确率不下降，保护集无新增错误，无新增执行错误。否则保留基线并记录原因。'
for item in rules:
    item["sop"].update(reviewed.get(item["rule_id"] + "@" + item["rule_version"], {}))
    # Preserve the official template's per-rule shape while keeping one shared policy source.
    item['build_policy'] = payload['build_policy']
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps({'output': str(OUT), 'rules': len(rules), 'bytes': OUT.stat().st_size}, ensure_ascii=False))
