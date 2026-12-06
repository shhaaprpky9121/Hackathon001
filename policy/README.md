# O2 审核 SOP 与可执行 policy

本目录对应 62 个规则版本。原有的 B001 3.0、B001 3.1、R001、R022、R055 沿用各自的判定器。其余 57 条各有一份版本化 JSON，包含规则原文、可复核 SOP、建设策略和执行参数。构建会校验覆盖范围、计算规则来源摘要并生成 manifest。

## 五命令入口（官方契约）

`app.py` 是统一入口，参数与《执行与评分协议》1.3.1 第 1 节一致：

```bash
python3 app.py build    --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
python3 app.py infer    --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL [--facts FACTS_JSONL]
python3 app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
python3 app.py iterate  --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
python3 app.py evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

- `build / infer / annotate / iterate` 不读取参考答案；只有 `evaluate` 接收 references。
- `infer` 不带 `--facts` 时由 `engine/observe.py` 直接识图；带 `--facts` 时走离线事实回归。
- `build.py` / `infer.py` 仍可单独调用，参数与 `app.py` 同名子命令一致。

## 构建与模型网关

构建校验传入规则与 SOP 目录的逐字一致性，模型名取构建配置的 `model`。部署时通过环境变量提供网关：

```bash
export OPENAI_BASE_URL=https://your-gateway/v1
export OPENAI_API_KEY=...
export O2_MODEL=<模型名>     # 缺省取构建配置的 model
```

包含 PDF 的任务需要运行环境提供 `pdftoppm`。网关未配置或调用失败时，该单元输出执行错误，不崩溃。

## 识图：网关 + 缓存回放

`engine/observe.py` 分两层：

1. **网关（主路径）**：把该规则 `policy_params.facts` 的字段表和全部材料图一次性发给多模态模型，要求只回 `{facts, evidence}`，不生成标签。协议是 OpenAI 兼容（`/chat/completions` + `image_url` 的 base64 data URL），模型可换，只要能看图。
2. **缓存回放**：调用前先按指纹查本地缓存，命中就不调网关。

缓存指纹 = `规则版本 + 字段表 + 每页材料的字节摘要`，**不含 `audit_unit_id` / `material_id`**（这两者由操作系统随机分配）。因此：

- 同一张图换个随机 ID，缓存照样命中，回放时把 `page_index` 映射回当前任务的 `material_id`；
- 换一张没见过的图，指纹必然不同，一定不命中，**缓存无法伪造审核结果**。

控制方式：

```bash
export O2_OBSERVE_CACHE=/path/to/cache     # 自定义缓存目录
export O2_OBSERVE_CACHE=off                # 关闭缓存，强制走网关
# 不设时默认 <产物根>/.observe_cache（从 policy/ 跑则是 policy/.observe_cache）
```

**缓存在仓库里**：`policy/.observe_cache/` 已随仓库提交，收录公开开发集 64 个单元的真实识图结果（`source=model`，DeepSeek `deepseek-flash` 产出）。`build` 会把它复制到产物根目录 `<out>/.observe_cache`，所以**评委不配任何密钥也能跑出同一批结论**；要验证真实在线识图，设 `O2_OBSERVE_CACHE=off` 即可。

缓存文件里只存 `facts`、`evidence`（按 `page_index`）和 `source`。人工复核产出的对照事实可以按同样格式写入缓存当种子，用于在没有模型密钥时跑通端到端；此时 `source` 应为 `seed`，与模型结果区分。

导入种子：

```bash
python3 seed_cache.py --facts observed_facts.jsonl \
  --input audit_inputs.jsonl --artifacts /tmp/o2-62-artifacts \
  --cache /tmp/o2-cache
```

`seed_cache.py` 会把 evidence 的 `material_id` 转成 `page_index` 落盘，指纹算法与 `observe()` 完全相同，因此导入后 `infer` 能直接命中。这是人工标注唯一合规的用法：不进运行时评分，只作为可复现的对照集。

## 产物结构

```
BUILD_DIR/
  artifact_manifest.json     # entries: rule_id / rule_version / artifact_version / path / sha256
  engine/
    policy.json              # {rule_id@version: 结构化 policy}
    model_config.json        # model / general / supplement（来自 --config）
    sop_catalog.json         # 62 条可复核 SOP 目录
    contracts.py             # 公开校验器
    decide.py generic.py checks.py normalize.py observe.py
```

## 结构化事实入口

```bash
python3 infer.py --artifacts /tmp/o2-62-artifacts \
  --input audit_inputs.jsonl --facts observed_facts.jsonl --out predictions.jsonl
```

事实文件按 `audit_unit_id` 对应任务，每行包含 `facts`。依赖视觉判断的结论须附 `evidence`，引用任务材料的整数源页。例如 R007：

```json
{"audit_unit_id":"example-1","facts":{"package_model":"A-01"},"evidence":[{"material_id":"pack-1","page_index":1,"fact":"包装型号字段显示 A-01"}]}
```

- 每条新增规则的 `policy_params.facts` 声明需要从材料提取的字段。尺寸、日期或适用条件按规则规定从任务字段读取。
- 观察不到或无法辨认时填 `null`。文字字段只有在完整清晰的规定范围内确认不存在时才加入 `facts.absent`。布尔观察只有明确为否才填 `false`。
- R022 的编号可读状态使用 `material_number_present`。R050 的组件表保留已确认配对，并将不可读的个别字段填 `null`。
- 上游读取失败可用事实行顶层的 `error_code` 报告。缺少整条事实记录也会输出执行错误。

## 迭代语义

`feedback` 严格按 `feedback.schema.json`，只含 `packet_id / audit_unit_id / teacher_proposal / teacher_source`，**不含决策**。接受、拒绝或搁置放在 `--input REPAIR_JSONL`：

```json
{"packet_id":"p1","audit_unit_id":"...","decision":"accept",
 "policy_patch":{"rule_id":"R060","rule_version":"3.0","set":{"artifact.revision_note":"..."}},
 "reason":"...","rule_citations":["..."]}
```

- `decision` 取 `accept / reject / defer`；`accept` 必须带 `policy_patch`，否则降级为 `defer`。
- 无 `accept` 时动作为 `no_change`，候选与 base 字节相同。
- 有 `accept` 时重算 `engine` 摘要并刷新 `artifact_manifest.json`，候选可直接再跑 `infer`。
- `base_artifact_sha256` 与 base 不一致时直接拒绝迭代。

## 标注

`annotate` 按 `annotation_task.schema.json` 逐目标抽取，输出四行格式并做协议自校验；失败重试一次，仍失败写入 `<out>.errors.json`，不污染标注文件。未配置网关时不产出标注，全部记入 errors。

## B001 的三类材料形态（作废 / 非实拍 / 主视图裁切）

`B001-3.x.json` 的 `policy_params` 有两个开关，判定逻辑在 `engine/decide.py`：

| 形态 | 参数 | 依据 | 结论 |
|---|---|---|---|
| 证明文件盖「作废」章 | `void_document_excluded: true` | 原文第 5 项：清楚标注作废的文件不作为有效证据，也不能单独用于满足要求 | reject |
| 包装图为设计稿/渲染稿（`source_type=design/render`） | `require_photo_for_package: true` | 原文：应提交包装**实拍图** | reject（只在全部包装图都不是 photo 时才判） |
| 主视图被裁切，但型号与编号完整可读 | — | B001 原文只要求「包装上清晰展示」，未要求四边完整；四边完整性属 R001 | **pass**（不额外加限制，避免用常识扩充规则） |

`source_type` 由任务 `metadata.material_context` 提供，不需要模型鉴别相机来源；`cert.voided` 由识图阶段产出（看清是 `true`，未见标注是 `false`，看不清是 `null`）。

## 当前验证范围

已验证：
- 结构化事实 → 审核输出（205 条事实层断言）；
- 五命令契约、构建原文一致性、迭代双路径、插件评测接入；
- **真实识图端到端**：DeepSeek `deepseek-flash` 跑公开开发集 64 单元，0 error，Q = 0.9556（详见 `output/O2_端到端识图实测_DeepSeek.md`）；
- B001 自制 11 例 × 2 版自测 22/22（`output/selftest_b001.py`）。

