# 证据依据插件 · o2.evidence

只回答一个问题：**这些结论引用的证据，站不站得住。**

分两层，必须分开报：

1. **引用结构**：材料在不在、页码越不越界、坐标合不合法、`fact` 是否为空
2. **内容支持**：这段 `fact` 在材料里到底有没有

第二层是位图做不到的——所以对图片材料，`grounded_rate` 如实返回 `null`，
并把这些条目标记为 `unverifiable`。**不因为"文件存在"就报 `grounded = true`。**

## 身份

| 项 | 值 |
|---|---|
| plugin_id | `o2.evidence` |
| plugin_version | 1.0.0 |
| input_schema_version | 1.3.1 |
| 入口 | `evidence_plugin:evaluate` |
| 目录 | `plugins/o2.evidence/` |

## 接口

```python
evaluate(inputs, outputs, references, context) -> dict
```

`references` 可为空——本插件的判定不依赖标准答案，只看引用与材料本身。

## 指标

| 名称 | 含义 |
|---|---|
| `evidence_total` | 证据条目总数 |
| `reference_validity_rate` | 结构合法的比例 |
| `material_missing_count` | 引用了不存在的材料 |
| `page_out_of_range_count` | 页码越界 |
| `bbox_invalid_count` | 坐标越界或 x1≥x2 / y1≥y2 |
| `fact_empty_count` | `fact` 为空 |
| `grounded_rate` | 内容被材料支持的比例（位图场景为 `null`） |
| `unverifiable_count` | 无法核验的条数 |
| `content_unsupported_count` | 有文字证据但不支持该结论 |
| `grounded_claim_without_verification` | 声称已核验却没有依据——最严重的一类 |

## 单独跑

```bash
python3 plugins/evaluate_cli.py --plugin o2.evidence \
  --inputs <任务.jsonl> --outputs <结论.jsonl> --references <真值.jsonl> \
  --assets-root <素材根目录> --out report.json
```

## 自己测

```bash
python3 plugins/tests/test_isolation.py   # 29 项：崩溃 / 超时 / 禁用 / 只读
```
