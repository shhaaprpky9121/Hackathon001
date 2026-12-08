# 证据依据插件 · o2.evidence

版本 1.2.0，输入协议 1.3.1。入口为 `evidence_plugin:evaluate(inputs, outputs, references, context)`。插件使用审核任务、预测、原材料和同版本构建规则，可以传空参考集。

## 裁判可核对的指标

| 指标 | 含义 |
|---|---|
| `reference_validity_rate` | 结构合法条目 / 证据总数。一条证据有多处问题时，非法条目只计一次，每种问题仍分别计数。 |
| `bbox_coverage` | 带有效坐标且通过结构检查的证据 / 证据总数。省略坐标合法，显式 `null` 非法。 |
| `verification_coverage` | 已判断文本支持或不支持的条目 / 证据总数。 |
| `grounded_rate` | 文本支持的条目 / 已核验条目。分母为零时返回 `null`。 |
| `unverifiable_count` | 结构有效但缺少可核验证据的条数。 |
| `content_not_evaluated_count` | 引用结构非法而跳过内容核验的条数。 |

逐单元报告包含审核结论及理由、规则原文、产物版本和轨迹 ID。原预测的引用带材料 ID、源页、原始事实陈述、坐标和内容核验状态。插件独立提取原材料字段，保留文字和 OCR 位置。B001 的包装型号、材料编号与证明日期，以及 R010、R014、R041、R048 的可读字段可用于复算对应条件。适用条件来自任务申报。优先分支成立时，报告按同版本规则停止检查后续条件。

完整陈述和能从同页找到的文字片段分别记录。用于复算的字段标出来源，遇到冲突值保留待确认。布局、遮挡、附签连接、跨材关联和完整性等视觉判断可凭页面的原图、框和规则条文人工复核。引用坐标只核查框内文字。PDF 有文本层时按源页读字，带框核验仍需要可用坐标。

## 运行

```bash
python3 plugins/evaluate_cli.py --plugin o2.evidence \
  --inputs tasks.jsonl --outputs predictions.jsonl --references references.jsonl \
  --policy-bundle artifacts/engine/policy.json --out report.json
```

相对素材路径默认从任务文件所在目录解析，可用 `--assets-root` 覆盖。规则复算需要实际用于本轮预测的产物配置，可用 `--policy-bundle` 或 `O2_EVIDENCE_POLICY_BUNDLE` 指定。图像默认使用本地自动 OCR，macOS 支持 Vision，安装 Tesseract 的环境可显式指定 `--ocr tesseract --ocr-lang chi_sim+eng`。OCR 按图片复用。缺少 OCR 或识别失败时，报告保留源材料引用与待复核状态。PDF 文本读取使用可选依赖 `pypdf` 或 `PyPDF2`。
