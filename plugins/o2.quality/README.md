# 结论质量插件 · o2.quality

只回答一个问题：**这批审核结论，判对了多少。**

不参与审核、不改结论、不读图片，只拿「任务 + 你的结论 + 标准答案」做对照。

## 身份

| 项 | 值 |
|---|---|
| plugin_id | `o2.quality` |
| plugin_version | 1.1.0 |
| input_schema_version | 1.3.1 |
| 入口 | `quality_plugin:evaluate` |
| 目录 | `plugins/o2.quality/` |

## 接口

```python
evaluate(inputs, outputs, references, context) -> dict
```

- `inputs`：审核任务（`audit_inputs.jsonl` 的行）
- `outputs`：待评估的结论（`infer` 产出）
- `references`：标准答案（**只在评测进程里出现**）
- `context`：至少含 `schema_version` 和 `purpose`，可传入 `artifact_versions` 校验执行版本

返回六个必填字段：`plugin_id`、`plugin_version`、`input_schema_version`、
`metrics`、`diagnostics`、`errors`。函数**不修改任何入参**。

## 指标

| 名称 | 含义 |
|---|---|
| `accuracy` | 标签与适用性同时正确的单元占比（A） |
| `correct_decisive_coverage` | 真值为 pass/reject 的单元里判对的比例（U） |
| `quality` | `0.7A + 0.3U` |
| `machine_review_rate` | 机审覆盖率 |
| `machine_accuracy` | 机审范围内的准确率 |
| `applicability_accuracy` | 适用性判断准确率 |
| `label_only_accuracy` | 只看标签的准确率 |
| `counts` | 包含正确、非法、缺失、执行错误、额外单元以及无法识别单元 ID 的记录数 |

## 九种边界（都有测试）

全 ambiguous、全缺失、重复输出、执行错误、非法标签、规则版本不符、
多余单元、空集合、混合场景。空集合时分母为 0，指标返回 `null` 并说明原因，
不编造 0 或 1。

## 单独跑

```bash
python3 plugins/evaluate_cli.py --plugin o2.quality \
  --inputs  <任务.jsonl> --outputs <结论.jsonl> --references <真值.jsonl> \
  --out report.json
```

需要核对运行产物时，添加 `--artifact-manifest` 并指向该批预测实际使用的清单。清单缺失的规则版本和预测版本不匹配的单元均判为非法。版本对比可用 `--baseline-artifact-manifest` 独立校验基线。

## 自己测

```bash
python3 plugins/tests/test_boundaries.py   # 54 项
python3 plugins/tests/check_parity.py      # 与官方 quality.py 对拍 300 组
```
