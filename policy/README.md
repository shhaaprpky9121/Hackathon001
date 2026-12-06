# O2 审核 SOP 与可执行 policy

本目录对应 62 个规则版本。原有的 B001 3.0、B001 3.1、R001、R022、R055 沿用各自的判定器。其余 57 条各有一份版本化 JSON，包含规则原文、可复核 SOP、建设策略和执行参数。构建会校验覆盖范围、计算规则来源摘要并生成 manifest。

## 构建和回归

评测入口可以在本目录用官方参数调用。构建校验输入规则原文，模型名称从构建配置的 `model` 字段读取。部署时通过环境变量提供 `OPENAI_BASE_URL` 和 `OPENAI_API_KEY`。包含 PDF 的任务需要运行环境提供 `pdftoppm`。

```bash
python3 build.py --rules rules.jsonl --config config.json --out /tmp/o2-62-artifacts
python3 infer.py --artifacts /tmp/o2-62-artifacts --input audit_inputs.jsonl --out predictions.jsonl
python3 test_policies.py
```

测试经由构建产物和 `infer.py` 运行，覆盖符合、不符合、证据不足及优先条款，并用公开校验器核对每条输出的协议字段和证据。构建配置可以省略 `model` 来跑离线事实回归。需要图像提取而网关未配置或调用失败时，推理输出该单元的执行错误。

## 结构化事实入口

```bash
python3 infer.py --artifacts /tmp/o2-62-artifacts \
  --input audit_inputs.jsonl --facts observed_facts.jsonl --out predictions.jsonl
```

事实文件按 `audit_unit_id` 对应任务，每行包含 `facts`。依赖视觉判断的结论须附上 `evidence`，引用任务材料的整数源页。例如 R007：

```json
{"audit_unit_id":"example-1","facts":{"package_model":"A-01"},"evidence":[{"material_id":"pack-1","page_index":1,"fact":"包装型号字段显示 A-01"}]}
```

- 每条新增规则的 `policy_params.facts` 声明需要从材料提取的字段。尺寸、日期或适用条件按规则规定从任务字段读取。
- 观察不到或无法辨认时填 `null`。文字字段只有在完整清晰的规定范围内确认不存在时才加入 `facts.absent`。布尔观察只有明确为否才填 `false`。
- R022 的编号可读状态使用 `material_number_present`。R050 的组件表保留已确认配对，并将不可读的个别字段填 `null`。
- 上游读取失败可用事实行顶层的 `error_code` 报告。缺少整条事实记录也会输出执行错误。
- `policy_params.applies_when`、`priority` 和 `checks` 决定适用性、特别条款和各项条件，由判定引擎执行。OCR 或人工复核提供原始观察及证据定位。
- R036 和 R042 接收明确的任务声明证据；声明缺失按适用性未知处理。R008 和 R050 以任务提供的套装场景或组件申报判断范围。
- `O2_62条审核SOP_可复核版.json` 保留台账来源和复核记录。可执行版本与哈希以构建的 `artifact_manifest.json` 为准。

当前回归覆盖结构化事实到审核输出。真实模型的图像识别准确率和负责人签收仍待验证。
