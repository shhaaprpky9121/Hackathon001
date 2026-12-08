# 评估插件（两个独立包）

比赛评分里的「插件化 10 分」：把打分能力做成**可插拔的独立模块**。
审核结论由 `infer` 产生，**插件只做事后评估，绝不参与判定**。

对应 20 个检查点：L-FUNC-01~16（功能与故障）、L-STRUCT-01~04（结构隔离）。

## 两个插件（名字对照）

| 中文名 | plugin_id | 目录 | 一句话职责 |
|---|---|---|---|
| **结论质量插件** | `o2.quality` | `plugins/o2.quality/` | 判对了多少：A / U / Q + 九种边界情形 |
| **证据依据插件** | `o2.evidence` | `plugins/o2.evidence/` | 证据站不站得住：引用结构 + 内容是否支持 |

调用时三种写法都认：`o2.quality`、`quality`、`all`。
短名映射在 `evaluate_cli.py` 里做，五命令入口 `policy/app.py` 传的是短名，不用改它。

## 改哪里（同伴最常问的）

| 想改什么 | 改哪个文件 | 改完必须跑 |
|---|---|---|
| 指标算法、加新指标 | `o2.quality/metric_core.py` | `test_boundaries.py` + `check_parity.py` |
| 边界情形怎么判（全缺失、重复、错版本…） | `o2.quality/quality_plugin.py` | `test_boundaries.py` |
| 证据要查哪些项 | `o2.evidence/evidence_plugin.py` | `test_isolation.py` |
| 插件名、版本、超时 | 对应目录的 `manifest.json` | `evaluate_cli.py --list` |
| 加第三个插件 | 新建 `plugins/<id>/` + `manifest.json` | `test_registry.py` |

改指标口径时注意：`check_parity.py` 是拿官方 `quality.py` 对拍的，
改了 `metric_core.py` 还能 300 组零差异，才说明口径没跑偏。

## 目录

```
plugins/
  o2.quality/            ← 一个完整插件包：manifest + 代码 + 说明
    manifest.json
    quality_plugin.py    entry: quality_plugin:evaluate
    metric_core.py       A/U/Q 与九种边界（与官方 quality.py 对拍一致）
    README.md
  o2.evidence/
    manifest.json
    evidence_plugin.py   entry: evidence_plugin:evaluate
    README.md
  loader.py              扫描 */manifest.json 自动注册
  runner.py              进程隔离 / 超时 / 只读校验
  evaluate_cli.py        统一入口（--plugin / --disable / --compare / --list）
  tests/                 五套测试
```

**主流程只有三个文件**：`loader.py`、`runner.py`、`evaluate_cli.py`。
增删插件不需要改它们——这是 L-STRUCT-01 的证据。

## 插入 / 退出（三步）

```bash
# 1. 插入：把插件目录放进来
cp -R my_plugin/ plugins/my_plugin/

# 2. 确认被发现
python3 plugins/evaluate_cli.py --list

# 3. 退出：移走目录即可（或运行时禁用）
mv plugins/my_plugin /tmp/
# 或
python3 plugins/evaluate_cli.py --plugin all --disable o2.evidence ...
```

一个最小 manifest：

```json
{
  "plugin_id": "my.plugin", "plugin_version": "1.0.0",
  "input_schema_version": "1.3.1",
  "module": "my_plugin", "function": "evaluate",
  "timeout_seconds": 60
}
```

插件本体只有一个函数：`evaluate(inputs, outputs, references, context) -> dict`，
返回 `plugin_id / plugin_version / input_schema_version / metrics / diagnostics / errors`。

## 跑一次真实评估

```bash
python3 plugins/evaluate_cli.py --plugin all \
  --inputs     O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --outputs    O2_AI商品审核官_资料包/03_公开开发集/reference_predictions.jsonl \
  --references O2_AI商品审核官_资料包/03_公开开发集/references/audit_gold.jsonl \
  --assets-root O2_AI商品审核官_资料包/03_公开开发集/inputs \
  --compare    O2_AI商品审核官_资料包/03_公开开发集/reference_predictions.jsonl \
  --out report.json
```

上面这条用的是官方参考输出，`quality` 会得 **1.0**——它只用来验证算分口径，不是成绩。

要看真实成绩，把 `--outputs` 换成引擎自己跑出来的预测：

```bash
python3 plugins/evaluate_cli.py --plugin all \
  --inputs     O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --outputs    output/runs/公开集64单元_deepseek-flash_预测.jsonl \
  --references O2_AI商品审核官_资料包/03_公开开发集/references/audit_gold.jsonl \
  --assets-root O2_AI商品审核官_资料包/03_公开开发集/inputs \
  --compare    output/runs/公开集64单元_无密钥回放_预测.jsonl \
  --out output/plugin_report.json
```

期望：`quality` **0.9556**（A 0.9531 / U 0.9615、64 单元判对 61）、
证据 223 条、`readonly_ok: true`、版本比较「未变化 64」。
真实报告已归档在 `output/plugin_report.json`，可直接交。

## 版本比较（L-FUNC-16）

`--compare baseline.jsonl` 与基线逐单元比，写进报告的 `comparison`：

```json
{
  "available": true,
  "counts": {"fixed": 0, "new_error": 3, "unchanged": 61,
             "changed_still_wrong": 0, "missing_in_baseline": 0},
  "groups": {"B001@3.0": {...}, "B001@3.1": {...}},
  "details": [{"audit_unit_id": "...", "before": "pass", "after": "reject",
               "change": "new_error"}]
}
```

四条口径：

1. 分组键是 `audit_unit_id` + `rule_id@version`，**3.0 与 3.1 各算各的**；
2. 基线里没有答案的单元记为 `missing_in_baseline`，**不算修复**；
3. `error` / `invalid` / 缺失都不算「正确」，按同一套指标口径判定；
4. 判定对错复用 `o2.quality/metric_core.py`，与打分完全一致；
   比较由同一次质量插件调用完成。质量插件缺席、未选择或禁用时返回 `available: false`，其他插件仍可运行。

可用 `--artifact-manifest` 和 `--baseline-artifact-manifest` 分别绑定两批预测实际使用的产物版本。只需评估证据时，可以传入空的参考 JSONL。

## 隔离怎么做的

每次调用起**新进程**，输入以序列化副本传入，进程内比对输入哈希；超时直接 kill；
一个插件失败不影响其他插件；每个插件的目录会插到 `sys.path` 最前，
所以不同包可以有同名模块而互不干扰。

失败错误码：`plugin_failed` / `plugin_timeout` / `plugin_invalid_output` /
`readonly_input_violated`。这四种都不许伪装成业务结论。

**限制**：本运行器提供进程隔离与超时，**不提供容器级网络隔离**。
正式验收可由组织方通过只读挂载和无网络容器加强隔离。

## 测试

```bash
python3 plugins/tests/test_boundaries.py   # 54 项：九种边界 + 证据三类
python3 plugins/tests/test_isolation.py    # 29 项：崩溃 / 超时 / 禁用 / 只读 / 版本入报告
python3 plugins/tests/check_parity.py      # 300 组随机数据与官方 quality.py 对拍
python3 plugins/tests/test_registry.py     # 14 项：插拔增删不改主流程、坏 manifest 隔离
python3 plugins/tests/test_compare.py      # 修复 / 新增错误 / 未变化 / 版本不混算
python3 plugins/tests/test_judge_regressions.py
```

## 接到产品界面

运行 `python3 index11_server.py` 后，在审核台打开「插件配置」。开关会保存到当前浏览器。点击「运行评估（实时）」会把当前开关发送到 `/api/policy/evaluate`。页面显示服务端实际加载的版本、该轮的调用次数和可下载报告。关闭的插件不执行，两个开关都关闭时两者调用次数均为零。

「查看离线报告」从 `report_data.js` 读取对应组合，因此打开本地 HTML 时也可查看。`产品审核台/gen_report_data.py` 可重新生成这些快照。命令行的 `--compare` 可独立验证版本比较。

```bash
python3 产品审核台/gen_report_data.py   # 改了插件或预测后重跑
```

## 两条设计纪律

**① error 不等于 ambiguous。** 执行故障记 `execution_status=error`，不计正确但仍占分母；
业务判不了才是 `ambiguous`。混用会直接塌 Q 分。

**② 引用合法 ≠ 内容支持。** 证据插件先查「材料在不在、页码对不对、框合不合法」，
再查「这段话材料里到底有没有」。前者是结构，后者是语义，分开出指标（L-FUNC-10）。
位图可选用本地 Tesseract 核验框内完整事实。OCR 未启用或无法确认内容时，条目记入 `unverifiable_count`。若整批没有已核验条目，`grounded_rate` 为 `null`。详见[证据插件说明](o2.evidence/README.md)。
