# O2 审核 SOP 与可执行 policy

> **⚠️ 已归档（2026-12-07），停止维护。**
>
> 本目录是 2026-12-03 的提交快照，仅作历史留存。它的引擎（`decide.py` / `generic.py` / `checks.py`）与 SOP 目录已与主目录分叉，且不含识图模块。
>
> **现行主目录：[`policy/`](../../../../policy/)**
>
> - 识图 `engine/observe.py` + 观察缓存回放
> - 五命令统一入口 `app.py`
> - 62 条 policy 与 205 条事实层断言回归
> - 人工对照集导入 `seed_cache.py`
>
> 请勿在本目录继续修改；下文内容仅用于追溯 12-03 当时的实现状态。

---

本目录对应 62 个规则版本。原有 B001 3.0、B001 3.1、R001、R022、R055 沿用各自的判定器，其余 57 条各有一份版本化 JSON，含规则原文、可复核 SOP、建设策略和执行参数。构建会校验覆盖范围、按 `--rules` 的原文计算来源摘要并生成 manifest。

## 五命令入口（官方契约）

`app.py` 是统一入口，参数与《执行与评分协议》1.3.1 第 1 节逐字一致：

```bash
python3 app.py build    --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
python3 app.py infer    --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
python3 app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
python3 app.py iterate  --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
python3 app.py evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

- `build` 只依赖 `--rules` 与 `--config`，不依赖任何外部目录层级；整目录拷到任意路径均可运行。
- `build/infer/annotate/iterate` 不读取参考答案，只有 `evaluate` 接收 references。
- `rule_text` 与 `artifact.source_hash` 均由 `--rules` 的原文算出，62 条逐字一致。

## 产物结构

```
BUILD_DIR/
  artifact_manifest.json     # entries: rule_id / rule_version / artifact_version / path / sha256
  engine/
    policy.json              # {rule_id@version: 结构化 policy}，纯结构
    engine_config.json       # general / supplement / model（来自 --config）
    sop_catalog.json         # 62 条可复核 SOP 目录
    decide.py generic.py checks.py normalize.py
```

## 结构化事实入口

`infer` 需要一个事实文件。查找顺序：

1. `--facts FACTS_JSONL`（可选参数）
2. `<INPUT_JSONL>.facts.jsonl`
3. 环境变量 `O2_FACTS_JSONL`
4. 都没有 → 该单元输出 `execution_status=error`、`error_code=facts_missing`，不崩溃

事实文件每行按 `audit_unit_id` 对应任务，含 `facts` 与可选 `evidence`。例如 R007：

```json
{"audit_unit_id":"example-1","facts":{"package_model":"A-01"},"evidence":[{"material_id":"pack-1","page_index":1,"fact":"包装型号字段显示 A-01"}]}
```

- 每条规则的 `policy_params.facts` 声明需要从材料提取的字段。
- 观察不到或无法辨认填 `null`；文字字段只有在完整清晰范围内确认不存在才加入 `facts.absent`；布尔只有明确为否才填 `false`。
- 上游读取失败用事实行顶层 `error_code` 报告；缺整条事实记录也是执行错误。

## 模型网关（annotate 与识图）

全部走环境变量，便于容器注入：

```bash
export OPENAI_BASE_URL=https://your-gateway/v1
export OPENAI_API_KEY=...
export O2_MODEL=<模型名>       # 缺省取 config.json 的 model
```

未配置时 `annotate` 不产出标注，把每个目标写入 `<out>.errors.json`，进程不失败。

## 自检

```bash
python3 selfcheck.py          # 五命令端到端 + 62 条原文核验 + 189 条事实层回归
python3 test_policies.py      # 仅 policy 回归
```

`selfcheck.py` 期望输出 `10 通过 / 0 失败`。

## 迭代语义

`feedback` 严格按 `feedback.schema.json`，只含 `packet_id / audit_unit_id / teacher_proposal / teacher_source`，**不含决策**。接受、拒绝或搁置的决策放在 `REPAIR_JSONL`：

```json
{"packet_id":"p1","audit_unit_id":"...","decision":"accept",
 "policy_patch":{"rule_id":"R060","rule_version":"3.0","set":{"artifact.revision_note":"..."}},
 "reason":"...","rule_citations":["..."]}
```

- `decision` 取 `accept / reject / defer`；`accept` 必须带 `policy_patch`，否则降级为 `defer`。
- 无任何 `accept` 时动作为 `no_change`，候选与 base 字节相同。
- 有 `accept` 时重算 `engine` 摘要并刷新 `artifact_manifest.json`，候选产物可直接再跑 `infer`。
- 反馈包的 `base_artifact_sha256` 与 base 不一致时直接拒绝迭代。

## 当前验证范围

已验证：结构化事实 → 审核输出（189 条事实层断言）、五命令契约、62 条原文逐字一致、迭代双路径、插件评测接入。

尚未验证：真实图片的端到端识别准确率。`infer` 的 facts 目前来自人工复核或外部 OCR，识图网关（`extract_facts.py`）尚未接入，因此端到端 Q 值还不能出具。
