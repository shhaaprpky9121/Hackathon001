# B001 SOP/policy 可执行样板

这套样板回答一个问题：**"建设产物是否真的约束推理，而不只是展示文档？"**

## 与官方最小样例的区别

| | 官方 `04_最小对接样例` | 本样板 `sop/` |
|---|---|---|
| `build` 产出 | `policy.json` 里只有规则**原文**，`artifact_version` 固定 `minimal` | 结构化 SOP + `policy_params`，每个版本独立 `artifact_version` |
| `infer` 判定 | 把原文拼成提示词，让模型直接给结论 | 模型只提事实，**代码按 policy 算结论** |
| 版本差异 | 靠提示词里的文字 | `size_threshold_mm` 参数：3.0=100，3.1=80 |
| 能否验证 | 只能看输出 | 20 道官方真题对拍 20/20，含 90mm 版本反转 |

## 文件

- `B001-3.0.json` / `B001-3.1.json`：按官方 `SOP与建设policy空模板.json` 结构填写
  - `sop`：7 块（applicability / facts_to_check / evidence_requirements / normalization / decision_order / label_conditions / clarifications）
  - `build_policy`：10 块（原子能力 / 复用决策 / 数据要求 / 标注计划 / 模型配置 / 插件 / 质量门 / 预算 / 升级 / 回滚）
  - `policy_params`：可执行参数（阈值、编号正则、适用条件字段、日期是否含端点）
  - 两版唯一差异是阈值 + `diff_from_previous` 记录，**不共享常量**
- `engine/decide.py`：确定性判定引擎，6 步顺序固定（适用性 → 冲突 → 已证实不满足 → 未知 → 全满足）
- `engine/normalize.py`：型号 NFKC 归一化、编号格式、日期校验
- `build.py`：编译成 `sop/build_out/`，manifest 指向 `engine/` 子目录（不自引用）
- `tests/test_decide.py`：20 道真题对拍 + 版本反转断言 + 参数化实验

## 怎么跑

```bash
python3 sop/build.py sop/build_out          # 编译
python3 sop/tests/test_decide.py            # 验证
```

期望输出：

```
B001 真题对拍: 20/20 一致
90毫米 v3.0 = pass / v3.1 = reject
79毫米 v3.0 = pass / v3.1 = pass
参数化实验：阈值 100→pass, 80→reject, 95→pass（判定代码零改动）
```

## 关键设计点

1. **模型不判结论**：`facts` 契约由上游 OCR/多模态产出，引擎只消费。`decide.py` 里没有任何模型调用。
2. **阈值在 policy 不在代码**：改 `size_threshold_mm` 就能让同一事实结论反转，证明两版真隔离。
3. **不可读≠缺失**：`unreadable` 列表 → ambiguous；`model_absent_confirmed=True`（完整清晰范围内确认不存在）→ reject。这正是官方口径要求的区分。
4. **error 与业务结论分离**：`material_ok=False` → `execution_status=error`、`label=null`，绝不伪装成 ambiguous。
5. **哈希可核**：`build` 用官方两级算法（文件摘要 → 规范化 JSON 清单 → 目录摘要），manifest 指向 `engine/` 避免自引用。

## 验证中发现并修正的台账错误

原台账 B001 两行 H 列写了 `scenario.is_single_pack=true` 作为第四适用条件，但：

- 字段字典明确：`is_single_pack` "仅在相关规则需要时提供"
- 官方 20 道真题输入里 scenario 只有 `is_practice_box`，**没有这个字段**
- B001 原文适用条件只写市场 Q / 类别桌面灯 / 供电可充电 / 单件商品，未要求读该声明

若按原口径实现，20 道题会全部判 `unknown/ambiguous`（gold 里 18 道是 pass/reject）。已在台账 H3/H4 修正为三条件合取，并在 `12_建议改落实记录` 留痕。

这个错误与之前初审发现的 R036 属同类：**起草时加入原文未要求的字段**，属于"不自造规则"红线的违反。
