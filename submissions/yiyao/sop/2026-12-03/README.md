# O2 审核 SOP 与可执行 policy

本目录对应 62 个规则版本。原有的 B001 3.0、B001 3.1、R001、R022、R055 沿用各自的判定器。其余 57 条各有一份版本化 JSON，包含规则原文、可复核 SOP、建设策略和执行参数。构建会校验覆盖范围、计算规则来源摘要并生成 manifest。

## 构建和回归

在本目录运行：

```bash
python3 build.py /tmp/o2-62-artifacts
python3 test_policies.py
```

测试经由构建产物和 `infer.py` 运行，覆盖新增规则的符合、不符合、证据不足及规则特别边界。R054 的同号联系方冲突、R059 的同级冲突及 R060 的尺寸语义缺口保留为 `ambiguous`。

## 结构化事实入口

```bash
python3 infer.py --artifacts /tmp/o2-62-artifacts \
  --input audit_inputs.jsonl --facts observed_facts.jsonl --output predictions.jsonl
```

事实文件按 `audit_unit_id` 对应任务，每行有 `facts` 和可选的 `evidence`。证据引用任务材料的源页。例如 R007：

```json
{"audit_unit_id":"example-1","facts":{"package_model":"A-01"},"evidence":[{"material_id":"pack-1","page_index":1,"fact":"包装型号字段显示 A-01"}]}
```

- 每条新增规则的 `policy_params.facts` 声明需要从材料提取的字段。尺寸、日期或适用条件按规则规定从任务字段读取。
- 观察不到或无法辨认时填 `null`。文字字段只有在完整清晰的规定范围内确认不存在时才加入 `facts.absent`。布尔观察只有明确为否才填 `false`。
- 上游读取失败可用事实行顶层的 `error_code` 报告。缺少整条事实记录也会输出执行错误。
- `policy_params.applies_when`、`priority` 和 `checks` 决定适用性、特别条款和各项条件，由判定引擎执行。OCR 或人工复核提供原始观察及证据定位。
- R036 和 R042 接收明确的任务声明证据；声明缺失按适用性未知处理。R008 和 R050 以任务提供的套装场景或组件申报判断范围。
- `O2_62条审核SOP_可复核版.json` 保留台账来源和复核记录。可执行版本与哈希以构建的 `artifact_manifest.json` 为准。

当前验证范围为结构化事实到审核输出。OCR／多模态识别、原始图像端到端准确率与负责人签收仍待验证。
