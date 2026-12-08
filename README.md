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
| `index11.html` + `index11_server.py` | **正式前端**：审核 / 审核详情 / 版本对比 / 插件配置 / 规则管理 / 构建任务 / SOP 七视图；服务提供 `/api/health`、`/api/policy/builds`、`/api/policy/audit` | 唯一维护 |
| `产品审核台/` | 不带界面：`gen_data.py` / `gen_report_data.py` 两个数据生成脚本 + `assets/` 材料图（旧 `index.html`、`server.py`、`data.js` 已删） | 数据侧 |
| `policy/` | **审核引擎主目录**：62 条 policy + 识图（`engine/observe.py`）+ 五命令入口 `app.py` + `test_policies.py` | 唯一维护 |
| `artifacts/` | **可执行产物**（入库）：`engine/policy.json` 62 版、`artifact_manifest.json` 哈希清单、`.observe_cache/` 64 条真实识图结果 | 由 `build` 生成 |
| `plugins/` | 两个独立插件包：`o2.quality`（结论质量）、`o2.evidence`（证据依据），放目录即生效、移走即退出；详见 `plugins/README.md` | 唯一维护 |
| `tools/package.py` | 打提交包（`dist/O2_提交包.zip`，`dist/` 不入库） | — |
| `dist/` | 本地生成的提交包，解压即跑；不提交到仓库 | 本地 |
| `submissions/` | 按日期归档的历史提交快照（`2026-12-03` 已停止维护） | 只读 |
| `O2_AI商品审核官_备赛完整指南.docx` | 赛制解读 + 五类命令 + 评分构成 + 产品化插件化详解 | 全员 |
| `O2资料包逐文件说明书_小白版.docx` | 66 个文件逐个说明，「哪个现在必读」 | 全员 |
| `产品化与插件化落地方向.docx` | 25 分怎么做：16 项操作分档、两个插件、10 天排期 | C |
| `规则解读.docx` / `具体步骤.docx` / `思考.docx` | 早期草稿与笔记（含已修正的口径错误，**以工作簿为准**） | — |
| `SHEIN_AI创新挑战赛_答疑纪要_运营赛道(1).html` | 官方答疑纪要 | 只读 |
| `output/` | 实测报告、预测产物、自测脚本、提交说明、演示脚本、截图（`.bak.xlsx` 已忽略） | — |

> 口径以 `规则台账_62行判定口径补全.xlsx` 为唯一真相源。文档里与工作簿冲突的地方，一律以工作簿为准。

---

## 二、怎么看、怎么跑

**看产品原型（正式前端 `index11.html`，审核走真实引擎）**：

```bash
python3 index11_server.py               # http://127.0.0.1:8770/
```

未配置模型网关时，审核页显示「观察缓存回放」。选定规则版本后，点击「载入公开样例」填入该版本的材料和申报，再点击「开始审核」。
公开样例可从仓库自带的 `policy/.observe_cache/` 回放已有观察并重新判定。缓存未命中的新图需要配置模型网关或手工录入事实。

想看真实在线识图（任意新图）：

```bash
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=<key>
export O2_MODEL=deepseek-flash
export O2_OBSERVE_CACHE=off
python3 index11_server.py
```

在线审核会显示网关返回的证据框和实测 token 用量。用量以网关 `usage.total_tokens` 为准，也可合计网关分别提供的输入与输出 token，写入 `cost_units`。无可信用量的请求保留 `null`。组织方资源计量独立采集，自报用量不参与评分。未定位的证据按整页引用展示。

**重算前端数据**（从公开开发集重新生成 `index11-data.js`，依赖资料包）：

```bash
python3 产品审核台/gen_data.py          # 产出根目录 index11-data.js（62 规则 / 64 单元）
python3 产品审核台/gen_report_data.py   # 产出两份 report_data.js（评测对象 = output/runs 最新一轮真实跑测）
```


**跑官方自检**（3 秒，不联网、不调模型，只验接口与算分算术）：

```bash
cd O2_AI商品审核官_资料包/04_最小对接样例
python3 -B smoke.py        # 期望 passed: true
```

**台账相关脚本（一次性，会重写 xlsx；只有改台账结构时才跑，脚本会先自动备份 `.bak.xlsx`）**：

```bash
python3 output/build_sop_skeleton.py     # 补 62 版 × 6 步 SOP 骨架 + 09 审核流程表
python3 output/write_review_23_42.py     # 写 10_初审_R021-R040 工作表
```

> 这两个脚本读的是根目录的 `规则台账_62行判定口径补全.xlsx`，路径写死在脚本里；换机器跑请先改 `SRC`。
> 日常验证不需要跑它们，用 `policy/test_policies.py` 即可。

---

## 三、五类命令（交付接口，不可改签名）

签名（不可改）：

```bash
build    --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
infer    --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL [--facts FACTS_JSONL]
annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
iterate  --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

可直接复制的入口（仓库根开始，路径按资料包位置）：

```bash
# 1. 构建（换成自己的 rules/config 即可）
cd policy
python3 -B app.py build \
  --rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl \
  --config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json \
  --out ../artifacts

# 2. 识图 + 审核（仓库里 artifacts/ 已带缓存，无密钥也能跑）
python3 -B app.py infer \
  --input ../O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --artifacts ../artifacts --out /tmp/pred.jsonl

# 3. 算分
cd ../O2_AI商品审核官_资料包/03_公开开发集
python3 metric_reference.py --inputs inputs/audit_inputs.jsonl \
  --references reference_predictions.jsonl --predictions /tmp/pred.jsonl

# 4. 插件评测
cd ../../policy
python3 -B app.py evaluate --plugin quality \
  --inputs ../O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl \
  --outputs /tmp/pred.jsonl \
  --references ../O2_AI商品审核官_资料包/03_公开开发集/reference_predictions.jsonl \
  --out /tmp/report.json
```

`infer` 不给 `--facts` 时走真实识图；给 `--facts` 时用给定事实做离线回归（B001 自测即此用法）。
产物已入库，评委可直接跳过第 1 步用 `artifacts/` 跑 infer。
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

## 六、当前进度（2026-12-07）

| 模块 | 状态 |
| --- | --- |
| 契约冻结（26 列 / 13 字段 / 五命令） | 已冻结 |
| 规则原文 62 条一致性 | 已核对，逐字一致 |
| 判定口径 H–R 列 | 已起草，待 A 终审签字 |
| SOP 骨架 62 版 × 6 步 | 已生成，判断内容指针引用台账 |
| 台账审核流程 11 阶段 | 已定义（`09_台账审核流程`） |
| 初审 R021–R040 | 已完成（`10_初审_R021-R040`）：必改 3、建议改 8、通过 9 |
| 真实识图端到端 | 已跑通：DeepSeek `deepseek-flash`，公开集 64 单元**单轮 0 error，Q = 0.9556**（见 `output/O2_端到端识图实测_DeepSeek.md`） |
| 观察缓存 | 64 条真实识图结果入库，`build` 会复制进产物；清空密钥后 64/64 条结论与在线轮完全一致 |
| 正式前端（`index11.html` + `index11_server.py`） | 唯一前端：七视图可用，审核页端到端跑通（缓存命中，pass/reject 与参考一致），详情页可筛选不一致单元；最新缓存回归 63/64，Q=0.9891；旧内部调试台已删除 |
| 插件化 | 已完成：`o2.quality` + `o2.evidence` 两个独立包 + 自动注册 + 版本比较，113 项测试全绿；真实报告见 `output/plugin_report.json`（Q=0.9556） |
| 提交包 | `tools/package.py` 生成 `dist/O2_提交包.zip`（297 文件 / 4.9 MB），已实测解压后可起服务、可 build、可审核 |
| 演示录屏 | 未录：已备一键演示入口 + 3 分钟分镜（`output/演示脚本.md`）与 3 张截图 |
| 标注输出（annotate） | 真实网关跑通公开标注样例 3/3（status+value+label 一致，bbox 平均 IoU 0.745）；组织方 42 个隐藏目标未拿到，无法自评正式成绩 |
| 回归测试（2026-12-07） | 12 项全过：官方自检、205 断言、公开集 Q=0.9556、回放 64/64 一致、B001 22/22、R059/R060 12/12、台账原文 62/62、插件 81 项 + 300 轮对拍。见 `output/O2_回归测试_2026-12-07.md` |
