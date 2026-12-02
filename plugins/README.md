# 评估插件

比赛评分里的「插件化 10 分」：把打分能力做成**可插拔的独立模块**，换审核模型不影响打分，
关掉一个插件另一个照常工作。审核结论由 `infer` 产生，**插件只做事后评估，绝不参与判定**。

对应 20 个检查点：L-FUNC-01~16（功能与故障）、L-STRUCT-01~04（结构隔离）。

## 两个插件

| 插件 | plugin_id | 看什么 | 对应检查点 |
| --- | --- | --- | --- |
| 结论质量 | `o2.quality` | A / U / Q，九种边界情况 | L-FUNC-01~09 |
| 证据依据 | `o2.evidence` | 引用是否成立、内容是否支持 | L-FUNC-10~12 |

## 怎么跑

```bash
# 两个插件一起跑
python3 plugins/evaluate_cli.py \
  --plugin all \
  --inputs     O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --outputs    O2_AI商品审核官_资料包/03_公开开发集/reference_predictions.jsonl \
  --references O2_AI商品审核官_资料包/03_公开开发集/references/audit_gold.jsonl \
  --assets-root O2_AI商品审核官_资料包/03_公开开发集/inputs \
  --out report.json

# 只跑一个；禁用另一个（验证「禁用即零调用」）
python3 plugins/evaluate_cli.py --plugin all ... --disable evidence --out report.json
```

用官方参考输出跑，`quality` 应等于 **1.0**（64 个单元全对，机审率 0.8125）。

## 报告长什么样

```json
{
  "schema_version": "1.3.1",
  "inputs": { "sha256_before": {...}, "sha256_after": {...}, "readonly_ok": true },
  "plugins": {
    "quality": { "report": { "plugin_id": "o2.quality", "metrics": {...} }, "meta": {...} }
  },
  "disabled": { "evidence": { "invocations": 0, "reason": "disabled_by_caller" } }
}
```

`readonly_ok: true` 就是 L-STRUCT-03 的证据：跑完一轮，三个输入文件的哈希一个字节都没变。

## 三个设计纪律

**① error 不等于 ambiguous。** 执行故障记 `execution_status=error`，不计正确但仍占分母；
业务判不了才是 `ambiguous`。这两者混用会直接塌 Q 分，所以 `metric_core` 里把它们分开计数。

**② 引用合法 ≠ 内容支持。** 证据插件先查「材料在不在、页码对不对、框合不合法」，
再查「这段话材料里到底有没有」。前者是结构，后者是语义，两件事分别出指标（L-FUNC-10 的要求）。

**③ 核验不了就说核验不了。** 公开集全是 PNG 位图，没有文本层，插件的 `grounded_rate` 就是
`null`，`unverifiable_count` 记 197。**宁可报「无法核验」，也不虚报一条 grounded**——
这正是 L-FUNC-12 要考的点：「不能仅因文件存在就报告 grounded=true」。

## 测试

```bash
python3 plugins/tests/test_boundaries.py   # 54 项：九种边界 + 证据三类
python3 plugins/tests/test_isolation.py    # 27 项：崩溃 / 超时 / 禁用 / 只读
python3 plugins/tests/check_parity.py      # 与官方 quality.py 对拍 300 组随机数据
```

三个都必须全绿才算这块完成。`check_parity.py` 尤其重要：它证明我们的指标实现
和官方评分器**语义一致**，不是「自己觉得对」。

其中 L-FUNC-02 用的是官方细则给出的精确期望值，不是我们估的：

```
全 ambiguous 时：all=64, correct=12, accuracy=0.1875,
                machine_review_rate=0, machine_accuracy=null, quality=0.13125
```

## 隔离是怎么做的

每次调用起**新进程**，输入以序列化副本传入，进程内比对输入哈希；超时直接 kill；
一个插件失败不影响其他插件。

```python
runner.run_plugin("quality_plugin:evaluate", inputs, outputs, references, context,
                  timeout=30)
```

失败时的错误码：`plugin_failed` / `plugin_timeout` / `plugin_invalid_output` /
`readonly_input_violated`。这四种都不许伪装成业务结论。

**限制要说清**：本运行器提供进程隔离与超时，**不提供容器级网络隔离**。
官方口径也只要求前者；容器隔离由组织方按需施加。

## 接到产品界面上

`report.json` 的 `plugins[*].metrics` 直接给「插件配置」那一屏用（P-TASK-15）：

- 开/关开关 → 对应 `--disable`，关掉后 `disabled.invocations = 0`；
- 页面上的指标卡片 → 读 `summary[plugin_id].metrics`；
- 「运行评估」按钮 → 调 `evaluate_cli.py`，把 stdout 摘要显示出来。

## 还没做的

- 证据插件对 PDF 之外的文本类材料（如 `.txt` 清单）没有覆盖；
- 位图内容核验依赖 OCR 或视觉模型，目前**故意不做**——做了也拿不到可靠结论，
  反而会诱使实现去猜。若后续接了 OCR，只需在 `evidence_plugin._content_supported`
  里补一个分支，不影响其他部分。
