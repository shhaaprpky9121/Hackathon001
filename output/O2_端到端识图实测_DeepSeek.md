# O2 端到端识图实测（DeepSeek 网关 · 公开开发集 64 单元）

日期：2026-12-07　网关：`https://api.deepseek.com`　模型：`deepseek-flash`

## 结论

公开开发集 64 个单元在**同一轮**全部完成审核：0 error / 0 invalid / 0 missing，质量分 **Q = 0.9556**。

| 指标 | 值 | 说明 |
|---|---:|---|
| 标签准确率 | 0.953（61/64） | 三分类 pass / reject / ambiguous |
| 适用性准确率 | 1.000（64/64） | applicable 判断全对 |
| 联合正确 A | 0.953 | 标签 + 适用性同时正确 |
| 确定结论准确 U | 0.9615 | 有明确标签时的准确率 |
| Q = 0.7A + 0.3U | **0.9556** | 官方 `metric_reference.py` 输出 |
| 机器可审率 | 0.828 | 给出确定结论的比例 |

错判 3 条：参考 pass 判成 reject 2 条，参考 ambiguous 判成 pass 1 条。都不是协议错误，是识别或判定口径偏差。

## 无密钥可复现

`policy/.observe_cache/` 收录了这一轮 64 个单元的真实识图结果（`source=model`），`build` 会把它复制到产物根目录。实测：**清空全部 `OPENAI_*` 环境变量**后重跑，64/64 条与在线轮完全一致（label + applicability + reason_code 全同），0 error。

要验证真实在线识图，`O2_OBSERVE_CACHE=off` 即可强制走网关。

## 迭代过程（每轮都是实测）

| 轮次 | 改动 | 完成 / 错误 | Q |
|---|---|---|---:|
| 0 | 未接网关 | 0 / 64（`observation_gateway_not_configured`） | — |
| 1 | 模型名环境变量兜底 + 输出解析容错 + 重试 | 51 / 13 | 0.7673 |
| 2 | 证据字段白名单清洗 | 60 / 4 | 0.8946 |
| 3 | applicable 缺证据时退回整页引用 | 64 / 0（在 2 的基础上补跑 4 条） | 0.9556（拼接） |
| 4 | 证据缓存改用材料序号 + B001 增两条形态判定 | **64 / 0（单轮完整）** | **0.9556** |

第 3 轮是「前 60 条 + 重跑 4 条」拼接，数字只作过程参考；第 4 轮是一轮跑完的完整结果，也是缓存、产物、报告采用的最终版本。

## 三个协议/工程问题的根因

1. **整批 `observation_gateway_not_configured`**：官方 `04_最小对接样例/config.json` 的 `model` 是 `null`，`build.py` 原样写进 `engine/model_config.json`，`observe()` 只认传入参数。改为 `model = model or os.environ.get("O2_MODEL")`。
2. **11 条 `observation_response_invalid`**：`deepseek-flash` 会输出 ```json 围栏或前后解释文字，`max_tokens=4096` 偏紧。改为容错抽取、`max_tokens=8192`、失败重试一次。
3. **证据整条被协议判 invalid**（`blank_evidence_fact` / `invalid_evidence_fields` / `required_visual_evidence_missing` / `duplicate_evidence`）：
   - 输出侧按协议白名单裁剪（`material_id/page_index/fact/bbox/rule_quote`），去重、丢非法 bbox；
   - 结论为 applicable 但模型没给证据时，退回「第一张材料整页 + 首个可读事实」（协议允许整页引用并说明定位限制）；
   - 缓存回放原先用 `page_index` 当键，多图单元的页码都是 1，回放后指向同一张图产生重复证据——改为按材料序号存储。

## 与 B001 形态判定联动（本轮新增）

| 形态 | 依据 | 结论 |
|---|---|---|
| 证明文件标「作废」 | B001 原文第 5 项 | reject |
| 包装图是设计稿/渲染稿（`source_type=design/render`） | 原文要求「包装实拍图」 | reject |
| 主视图裁切但型号编号完整可读 | 原文只要求「包装上清晰展示」，四边完整性属 R001 | pass（不额外加限制） |

自制 11 例 × 2 版本自测 **22/22**（`output/selftest_b001.py`），其中 C08 作废章、C12 设计稿两条是新增覆盖。

## 复现

```bash
cd policy
python3 -B app.py build --rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl \
  --config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json --out /tmp/qa

# 有密钥：在线识图
export OPENAI_BASE_URL=https://api.deepseek.com OPENAI_API_KEY=<key> O2_MODEL=deepseek-flash
export O2_OBSERVE_CACHE=off
python3 -B app.py infer --input ../O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --artifacts /tmp/qa --out /tmp/e2e.jsonl

# 无密钥：缓存回放（结果与上面一致）
python3 -B app.py infer --input ../O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --artifacts /tmp/qa --out /tmp/e2e.jsonl

cd ../O2_AI商品审核官_资料包/03_公开开发集
python3 metric_reference.py --inputs inputs/audit_inputs.jsonl \
  --references reference_predictions.jsonl --predictions /tmp/e2e.jsonl
```

在线一轮约 18–20 分钟（64 单元、128 张图逐张推理）；缓存回放约 3 秒。
