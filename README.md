# Hackathon001

SHEIN AI 创新挑战赛 · 运营赛道 · **O2「AI 商品审核官」** 参赛仓库。

一句话说清这道题：给一段自然语言审核规则 + 一份商品申报材料（图片／文字／证明），系统要输出
`pass / reject / ambiguous`，并定位证据、说清用了哪个版本的规则；规则更新后要能对比、能回退。

作品提交截止：**2026-12-09 23:59**。

---

## 一、仓库结构

| 路径 | 是什么 | 谁维护 |
| --- | --- | --- |
| `O2_AI商品审核官_资料包/` | 官方资料包（66 个文件）：规则包、协议与评分、公开开发集、最小对接样例 | 只读，勿改 |
| `规则台账_62行判定口径补全.xlsx` | **核心工作簿**：62 条规则版本的判定口径、SOP、版本差异、陷阱用例、复核签收、初审记录 | A 主笔，全员用 |
| `产品审核台/` | 产品化原型：五视图静态站（规则管理／构建任务／审核详情／版本对比／插件配置） | C |
| `policy/` | **审核引擎主目录**：62 条 policy + 识图（`engine/observe.py`）+ 五命令入口 `app.py` | 唯一维护 |
| `submissions/` | 按日期归档的历史提交快照（`2026-12-03` 已停止维护） | 只读 |
| `O2_AI商品审核官_备赛完整指南.docx` | 赛制解读 + 五类命令 + 评分构成 + 产品化插件化详解 | 全员 |
| `O2资料包逐文件说明书_小白版.docx` | 66 个文件逐个说明，「哪个现在必读」 | 全员 |
| `产品化与插件化落地方向.docx` | 25 分怎么做：16 项操作分档、两个插件、10 天排期 | C |
| `规则解读.docx` / `具体步骤.docx` / `思考.docx` | 早期草稿与笔记（含已修正的口径错误，**以工作簿为准**） | — |
| `SHEIN_AI创新挑战赛_答疑纪要_运营赛道(1).html` | 官方答疑纪要 | 只读 |
| `output/` | 生成脚本与中间产物（`.bak.xlsx` 已忽略） | — |

> 口径以 `规则台账_62行判定口径补全.xlsx` 为唯一真相源。文档里与工作簿冲突的地方，一律以工作簿为准。

---

## 二、怎么看、怎么跑

**看产品原型**（不需要服务器，直接开）：

```bash
open 产品审核台/index.html
```

**重算原型数据**（从公开开发集重新生成 `data.js`）：

```bash
python3 产品审核台/gen_data.py
```

**跑官方自检**（3 秒，不联网、不调模型，只验接口与算分算术）：

```bash
cd O2_AI商品审核官_资料包/04_最小对接样例
python3 -B smoke.py        # 期望 passed: true
```

**台账相关脚本**：

```bash
python3 output/build_sop_skeleton.py     # 生成 62 版 × 6 步 SOP 骨架
python3 output/write_review_23_42.py     # 写初审记录工作表
```

---

## 三、五类命令（交付接口，不可改签名）

```bash
build    --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
infer    --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
iterate  --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

`build / infer / annotate / iterate` 都**不读参考答案**；只有 `evaluate` 在隔离进程里拿真值。

---

## 四、四条不能碰的红线

1. **输出必须是 JSONL**，13 个必填字段一个不能少。改成 PDF／Excel 直接判 invalid，且分母照算。
2. **枚举值不能写错**：`applicability` 是 `applicable / not_applicable / unknown / null`（不是布尔）；
   `label` 是 `pass / reject / ambiguous / null`；字段名是 `execution_status`（不是 `status`）。
3. **`error` 与 `ambiguous` 严格分开**：error 是运行故障（`label=null` + `error_code` 非空），
   ambiguous 是业务判不了。混用会直接塌 Q 分。
4. **规则原文逐字照抄**，禁止改写、禁止自补阈值。R059／R060 的语义缺口必须如实标注「未定义，不得自补」。

---

## 五、协作约定

- **分支**：`main` 保持可用；个人改动走 `feat/<姓名>-<内容>` 或 `fix/<姓名>-<内容>`，合并前自查一次。
- **提交信息**：`类型: 一句话`，类型用 `feat / fix / docs / refactor / chore`。例：
  `fix: 台账 P 列 error 与 ambiguous 分离`。
- **不要提交**：`.DS_Store`、`*.bak.xlsx`、`__pycache__`、任何 API Key（走环境变量）。
- **二进制文件**（docx／xlsx／图片）改了就整份提交，不做冲突自动合并——**改之前先 `git pull`**，
  避免两人同时改同一份 xlsx 产生不可合并的冲突。
- **密钥**：模型 Key 只放本地环境变量或 `config.local.json`（已在 `.gitignore` 中）。

---

## 六、当前进度（2026-12-02）

| 模块 | 状态 |
| --- | --- |
| 契约冻结（26 列 / 13 字段 / 五命令） | 已冻结 |
| 规则原文 62 条一致性 | 已核对，逐字一致 |
| 判定口径 H–R 列 | 已起草，待 A 终审签字 |
| SOP 骨架 62 版 × 6 步 | 已生成，判断内容指针引用台账 |
| 台账审核流程 11 阶段 | 已定义（`09_台账审核流程`） |
| 初审 R021–R040 | 已完成（`10_初审_R021-R040`）：必改 3、建议改 8、通过 9 |
| 产品原型（商家工作台 + 6 视图） | 可点通：上传→构建→审核工作台；SOP 样板 + 5 个辅助视图（数据用公开集，B001 判定链在浏览器内真跑） |
| 插件化 | 已完成：两个插件 + 隔离运行器 + 81 项测试全绿（`plugins/`） |
| 提交包 / 演示录屏 | 未开始 |
