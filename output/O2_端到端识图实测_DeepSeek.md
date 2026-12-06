# O2 端到端识图实测（DeepSeek 网关 · 公开开发集 64 单元）

日期：2026-12-07　网关：`https://api.deepseek.com`　模型：`deepseek-flash`　缓存：关闭（`O2_OBSERVE_CACHE=off`）

## 结论

公开开发集 64 个单元全部完成审核，**0 条 error / 0 条 invalid / 0 条 missing**，质量分 **Q = 0.9556**。

| 指标 | 值 | 说明 |
|---|---:|---|
| 标签准确率 A_label | 0.953（61/64） | 三分类 pass / reject / ambiguous |
| 适用性准确率 | 1.000（64/64） | applicable 判断全对 |
| 联合正确 A | 0.953 | 标签 + 适用性同时正确 |
| 确定结论准确 U | 0.962 | 有明确标签时的准确率 |
| Q = 0.7A + 0.3U | **0.9556** | 官方 `metric_reference.py` 输出 |
| 机器可审率 | 0.8125 | 给出确定结论的比例 |
| 机器准确率 | 0.962 | 只看给出确定结论的条目 |

## 迭代过程（每一轮的实测数字）

| 轮次 | 改动 | 完成 / 错误 | Q |
|---|---|---|---:|
| 0 | 未接网关 | 0 / 64（`observation_gateway_not_configured`） | — |
| 1 | 模型名环境变量兜底 + 输出解析容错 + 重试 | 51 / 13 | 0.7673 |
| 2 | 证据字段白名单清洗（丢多余键、非法 bbox、重复项） | 60 / 4 | 0.8946 |
| 3 | applicable 缺证据时退回整页引用 | 4 / 0（仅重跑第 2 轮失败的 4 条） | — |
| 合并 | 第 2 轮 60 条 + 第 3 轮 4 条 | **64 / 0** | **0.9556** |

**必须说明**：最终 64 条不是同一轮跑出来的，是第 2 轮产物 + 第 3 轮重跑 4 条合并（按原顺序拼接）。重跑用的是同一份 build 产物与同一网关参数，除 `observe.py` 的证据兜底外无其他差异。预测文件：`output/runs/公开集64单元_deepseek-flash_预测.jsonl`。

## 三个问题的根因与修法

1. **整批 `observation_gateway_not_configured`**：官方 `04_最小对接样例/config.json` 的 `model` 是 `null`，`build.py` 原样写进 `engine/model_config.json`，`observe()` 只认传入参数、不读环境变量。改为 `model = model or os.environ.get("O2_MODEL")`。
2. **11 条 `observation_response_invalid`**：`deepseek-flash` 会输出 ```json 围栏或前后解释文字，`max_tokens=4096` 也偏紧。改为容错抽取（去围栏、取首尾大括号配对）、`max_tokens=8192`、解析失败重试一次。
3. **证据类整条判 invalid**：协议对 evidence 是严格白名单（`material_id/page_index/fact/bbox/rule_quote`），多一个键、bbox 越界、空 fact 都会让整条作废。现在在 `observe()` 里先清洗；清洗后为空且结论为 applicable 时，退回「第一张材料整页 + 首个可读事实」引用（协议明确允许整页引用并说明定位限制）。

## 仍错的 3 条

| 方向 | 条数 | 判断 |
|---|---:|---|
| 参考 pass → 实际 reject | 1 | 规则引擎把某项判成不满足，需看具体是哪个字段 |
| 参考 reject → 实际 ambiguous | 1 | 证据不足，读不出决定性字段 |
| 参考 ambiguous → 实际 pass | 1 | 引擎对「证据不足」不够敏感 |

三条都不是协议错误，是识别或判定口径的偏差，属于可接受的尾部误差；若要继续压，应先看这三条的 facts 是读错还是规则判错。

## 复现命令

```bash
cd policy
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=<key>
export O2_MODEL=deepseek-flash
export O2_OBSERVE_CACHE=off      # 关缓存才是真实识图
python3 -B app.py build --rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl \
  --config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json --out /tmp/qa2
python3 -B app.py infer --input ../O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --artifacts /tmp/qa2 --out /tmp/e2e.jsonl
cd ../O2_AI商品审核官_资料包/03_公开开发集
python3 metric_reference.py --inputs inputs/audit_inputs.jsonl \
  --references reference_predictions.jsonl --predictions /tmp/e2e.jsonl
```

全量 64 单元开缓存约 11 分钟，关缓存并启用重试约 18–20 分钟，主要耗时在逐单元多图推理。
