# 证据依据插件 · o2.evidence

版本 1.1.0，输入协议 1.3.1。入口为 `evidence_plugin:evaluate(inputs, outputs, references, context)`。插件只使用审核任务、预测和材料，可以传空参考集。

## 裁判可核对的指标

| 指标 | 含义 |
|---|---|
| `reference_validity_rate` | 结构合法条目 / 证据总数。一条证据有多处问题时，非法条目只计一次，每种问题仍分别计数。 |
| `bbox_coverage` | 带有效坐标且通过结构检查的证据 / 证据总数。省略坐标合法，显式 `null` 非法。 |
| `content_verification_rate` | 已判断文本支持或不支持的条目 / 证据总数。 |
| `grounded_rate` | 文本支持的条目 / 已核验条目。分母为零时返回 `null`。 |
| `unverifiable_count` | 结构有效但缺少可核验证据的条数。 |
| `content_not_evaluated_count` | 引用结构非法而跳过内容核验的条数。 |

逐条诊断带证据序号、问题码和内容核验原因。PDF 引用须与任务指定源页一致。装有 `pypdf` 或 `PyPDF2` 时可读取文本并检查已知的 PDF 页数。PDF 带框引用需要区域内文本，只有整页文本时会保留「无法核验」。

内容支持需要在指定材料中匹配完整事实文本。命中「型号」等部分词、匹配到更长编号的前缀、只找到文件，均不足以判支持。源材料路径限定在素材根目录内。文本核验的结果可作为人工复核的依据。

## 运行

```bash
python3 plugins/evaluate_cli.py --plugin o2.evidence \
  --inputs tasks.jsonl --outputs predictions.jsonl --references references.jsonl \
  --out report.json
```

相对素材路径默认从任务文件所在目录解析，可用 `--assets-root` 覆盖。位图核验可选启用本地 Tesseract，在系统安装可执行文件和所需语言包后添加 `--ocr tesseract --ocr-lang eng+chi_sim`。同一图片的 OCR 结果会复用。证据带框时只使用框内的识别文本。未匹配、识别失败或缺少依赖的条目保留「无法核验」。通过五命令入口调用时，可用 `O2_EVIDENCE_OCR=tesseract` 和 `O2_EVIDENCE_OCR_LANG=eng+chi_sim` 启用。
