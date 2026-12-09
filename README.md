# Hackathon001

SHEIN AI 创新挑战赛 · 运营赛道 · **GreenPass（O2「AI 商品审核官」）** 参赛仓库。

一句话说清这道题：给一段自然语言审核规则 + 一份商品申报材料（图片／文字／证明），系统要输出
`pass / reject / ambiguous`，并定位证据、说清用了哪个版本的规则；规则更新后要能对比、能回退。

作品提交截止：**2026-12-09 23:59**。

---

## 一、仓库结构

| 路径 | 是什么 | 谁维护 |
| --- | --- | --- |
| `O2_AI商品审核官_资料包/` | 官方资料包（66 个文件）：规则包、协议与评分、公开开发集、最小对接样例 | 只读，勿改 |
| `规则台账_62行判定口径补全.xlsx` | **核心工作簿**：62 条规则版本的判定口径、SOP、版本差异、陷阱用例、复核签收、初审记录 | A 主笔，全员用 |
| `index11.html` + `index11_server.py` | **正式前端**：审核 / 公开集结果 / 审核历史 / 插件配置 / 规则管理 / 构建任务 / SOP；服务提供 `/api/health`、`/api/policy/builds`、`/api/policy/audit` | 唯一维护 |
| `产品审核台/` | 不带界面：`gen_data.py` / `gen_report_data.py` 两个数据生成脚本 + `assets/` 材料图（旧 `index.html`、`server.py`、`data.js` 已删） | 数据侧 |
| `policy/` | **审核引擎主目录**：62 条 policy + 识图（`engine/observe.py`）+ 五命令入口 `app.py` + 编译期模型解释（`compile_policy.py`）+ 缺证追问（`gaps.py`）+ 三套测试 | 唯一维护 |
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
python3 -m pip install -r requirements.txt  # Excel、PDF 和图片格式支持
python3 index11_server.py               # http://127.0.0.1:8770/
```

商家审核页可上传商品图片直接提交。申报信息选填，支持 DOCX、DOC、XLSX、XLS、XLSM、PDF、图片、JSON、CSV 和文本。旧版 DOC 由 macOS 的 `textutil` 或 Linux 的 `antiword` 读取。扫描 PDF 和图片优先使用 macOS Vision（需 `swift`）或 Tesseract（中文需要安装对应语言包），识别不到申报字段时可由已配置的视觉模型补充抽取。
不需要任何模型密钥：命中 `artifacts/.observe_cache/` 直接回放，结论与在线识图一致；公开集样本可完整跑通。

想看真实在线识图（任意新图）：

```bash
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=<key>
export O2_MODEL=deepseek-flash
export O2_OBSERVE_CACHE=off
python3 index11_server.py
```

> **评测前必须先跑体检，这是会直接归零的一项**：公开集那 64 条之所以全对，是因为识图走了
> `artifacts/.observe_cache` 回放；隐藏评测集换图后必然命中不到缓存，没有网关就会变成
> `facts_unavailable`，基础质量 20 分（16 质量 + 4 对照）直接为 0。一条命令查三件事：
>
> ```bash
> python3 policy/check_artifacts.py     # 62 版是否齐 / engine 摘要是否被手改 / 缓存覆盖几成 / 网关配没配
> python3 policy/check_gateway.py      # 配了网关时，再验一遍小字识别准不准
> ```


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

## 六、当前进度（2026-12-08）

| 模块 | 状态 |
| --- | --- |
| 契约冻结（26 列 / 13 字段 / 五命令） | 已冻结 |
| 规则原文 62 条一致性 | 已核对，逐字一致 |
| 判定口径 H–R 列 | 已起草，待 A 终审签字 |
| SOP 骨架 62 版 × 6 步 | 已生成，判断内容指针引用台账 |
| 台账审核流程 11 阶段 | 已定义（`09_台账审核流程`） |
| 初审 R021–R040 | 已完成（`10_初审_R021-R040`）：必改 3、建议改 8、通过 9 |
| 真实识图端到端 | 已跑通：DeepSeek `deepseek-flash`，公开集 64 单元**0 error；产物重建后 64/64 全对（A = U = Q = 1.000）**，旧跑测 61/64（Q 0.9556）保留可对比 |
| 证据定位与核验 | 证据带框 116/223（52.0%，原 2.2%）；图片文字层 79/91 张转写成功，核验覆盖 0.507、核验过支持率 1.000；上传审核在临时文件删除前跑 `o2.evidence` |
| 实时评估接口 | `POST /api/policy/evaluate`：插件市场页「运行评估（实时）」按当前开关跑一遍 `evaluate_cli.py`，交付包解压后无密钥可用（约 0.2–1 s） |
| 观察缓存 | 64 条真实识图结果入库，`build` 会复制进产物；清空密钥后 64/64 条结论与在线轮完全一致 |
| 批量审核 + 群推送 | `POST /api/policy/batch-audit` + `batch-status`：公开集 64 单元缓存回放 0.36 s（24 pass / 28 reject / 12 ambiguous / 0 error），在线识图 2 单元 23.5 s；跑完可推飞书/企微群机器人（webhook 存本机 `push.local.json`，真实群尚未打通） |
| 规则页聚类 | 62 条按赛题十类归组（每类 6 条）+ B001 两版本单列，类目标签与版本下拉可叠加筛选 |
| 商家入口 | 进入即「提交审核」页；「提交记录」只显示 `C-` 件号的真实提交，公开集单元不混入 |
| 结论话术 | 结论统一为赛题口径 pass / reject / ambiguous，不再用中文别名，每档挂一句「下一步（给商家）」，缺证追问改为「还差哪几张图」；颜色只做辅助 |
| 正式前端（`index11.html` + `index11_server.py`） | 唯一前端：七视图可用，审核页端到端跑通（缓存命中，pass/reject 与参考一致），详情页可「只看不一致 3 条」，评估页展示本引擎真实 A/U/Q；旧内部调试台已删除 |
| 插件化 | 已完成：`o2.quality` + `o2.evidence` 两个独立包 + 自动注册 + 版本比较，113 项测试全绿；真实报告见 `output/plugin_report.json`（Q=0.9556） |
| 提交包 | `tools/package.py` 生成 `dist/O2_提交包.zip`（297 文件 / 4.9 MB），已实测解压后可起服务、可 build、可审核 |
| 演示录屏 | 未录：已备一键演示入口 + 3 分钟分镜（`output/演示脚本.md`）与 3 张截图 |
| 标注输出（annotate） | 真实网关跑通公开标注样例 3/3（status+value+label 一致，bbox 平均 IoU 0.745）；组织方 42 个隐藏目标未拿到，无法自评正式成绩 |
| 回归测试（2026-12-07） | 12 项全过：官方自检、205 断言、公开集 Q=0.9556、回放 64/64 一致、B001 22/22、R059/R060 12/12、台账原文 62/62、插件 81 项 + 300 轮对拍。见 `output/O2_回归测试_2026-12-07.md` |
| 模型编译（build 期） | 新增：`build --compile shadow/apply` 让模型读规则原文产出 `policy_params`，过结构闸/阈值闸/行为闸；默认 `off`，产物摘要逐字节不变。见 `policy/compile_policy.py` |
| 缺证追问（ambiguous） | 新增：`infer --gaps` 输出侧车（不进 13 字段契约），把 ambiguous 变成「还差什么、补什么能解开」，审核台结果卡已渲染；R059/R060 这类语义缺口单独标 `rule_gap`。见 `policy/gaps.py` |
| 回归（2026-12-08） | 默认 build 摘要与 `artifacts/` 一致；公开集 64 单元 label/applicability/reason 与入库基线逐条相同；205 断言、插件 113 项、官方自检全过；新增 `test_compile.py`、`test_gaps.py` |
| 数据看板（2026-12-08） | 新增：平台看「规则在怎么拦人」，商家看「我被谁拦、补什么」；数字由 `dashboard.py` 从 64 单元实测现算（结论/规则/原因码/缺口/耗时），页面不写死；`test_dashboard.py` 10 项自洽断言 |
| 审核件（2026-12-08） | 商家首页改为件列表 + 状态（— / ambiguous / pass / reject / closed）；审核台降级为新建提交；服务端 `case_store` 落件，件号可多次 run |
| 结论卡两动作（2026-12-08） | 补证重审带同一件号/申报字段/材料不清空；查看规则原文三跳（原因码→SOP→原文逐字） |
| 看板与版本联动（2026-12-08） | 规则命中条→件列表→详情；新规影响「我的 N 件里 M 件会翻」直接算 B001 80/100 mm 门槛 |
| 导航与异步体感（2026-12-08） | 商家三项 + 设置收纳；平台作业/洞察/治理三组；审核阶段条识图中→判定中→装配解释 |
| 商家新规影响（2026-12-09） | 只改商家侧：新规影响页拆成「这次改了什么（params 字段级 diff）/ 我的哪些件要动（只算 B001 真适用且带尺寸的件，按 80–100 带分 会挂·临界·一致）/ 我这件会被怎么查（申报值即时预演，61 条按检查对象分 11 组）/ 门槛试算（改数字结论实时翻）」；提交审核页输入框上方加一条自查（会查 N 条 · 缺几项 · 材料几份 · 这次改的 B001 管不管这批），申报面板补「供电方式」并加「切到 B001 示例」一键演示。全程本地读编译产物，不调模型、不产 pass 标签 |
| 结论环图交互（2026-12-09） | 失败归因 / 整体结论的环图：静态一圈对齐（原先"失败部分"扇区常驻外移，把环撑成锯齿），改成鼠标落到哪段才按角度把哪段沿中轴外移，其余扇区淡到 0.5；旁边那条结论同步轻微突出（图例项取 5px 光晕、失败榜单行浅底 + 名称加粗、失败口径按钮浅红底）。扇区命中按角度算而不是按图形边界，0.6% 的细段也点得中，榜单行 hover 也会反向把对应扇区拉出来 |
| 提交台去掉店铺层（2026-12-09） | 提交审核页左侧只留「品类分组」：店铺·账号那一列连同新增店铺入口一起撤掉，分组直接对商家可见；旧数据里的多店铺在加载时并成一个（只有带批次的分组才搬过来，空分组丢弃），提交时仍写 shop_id/shop_name，看板侧不受影响 |

---

## 七、两项 AI native 改造（2026-12-08）

原来的分工是「模型只把图变成事实，人把规则读成参数」，模型是可以拔掉的插件。这两项改造把
规则的**解释权**和**不确定性**从人手里移到系统里，五命令签名、13 字段、红线全部不动。

**1. build 期模型编译（`policy/compile_policy.py`）**

```bash
cd policy
python3 -B app.py build --rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl \
  --config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json \
  --out ../artifacts --compile shadow            # 只出报告，产物不变
python3 -B app.py build ... --compile apply --compile-rules R022   # 过闸才替换单条
```

产出 `产物根/compile_report.json`：每条规则的模型候选参数、与手写版的键级差异、
`unsupported`（模型拒绝自补的缺口）、三道闸门结论。闸门含义：

- **结构闸**：判定器类型、必需键、DSL 算子、`$facts` 引用必须合法；
- **阈值闸**：候选里每个数字都要在规则原文/SOP 里逐字找到，找不到就是「自补」，直接拦；
- **行为闸**：给 `--compile-facts`（每行 `{rule_id, rule_version, metadata, facts}`）时，
  用同一批事实把候选与手写版各判一遍，结论不同就拦；没给 fixture 就标 `unverified_behaviour`，不假装验过；
- **契约闸**：候选改了 `facts` 字段表会让观察缓存指纹失效，默认拒绝 apply，需 `--allow-contract-change`。

模型响应有 `.compile_cache/`（按提示词摘要+模型名），同一提示词不重复调；无网关时降级为
`source=error` 并在报告里写明，build 不崩、产物不变。

**2. ambiguous → 缺证追问（`policy/gaps.py`）**

```bash
python3 -B app.py infer --input ... --artifacts ../artifacts --out /tmp/pred.jsonl --gaps /tmp/gaps.jsonl
```

追问从引擎自己的判定轨迹（S02/S03/S05、`_debug.unknown`）派生，**不重判、不改 label**：

- 追问是侧车文件，13 字段预测一个都没多；
- 证据缺口（补拍/补件/补申报字段）`can_resolve=true`；规则缺口（原文未定义）`can_resolve=false`，
  不假装补材料能解；
- 想改措辞可设 `O2_GAP_PHRASE=1` + 网关，模型只重写 question 与 supply，字段和结论不动，
  失败自动退回引擎原文（`phrasing_source` 如实记录 `model` / `engine`）。

服务端 `/api/policy/audit` 会把 gap 一起返回，审核台结论卡多一块「缺证追问」；
`index11.html` 需重启服务才能看到（页面本身不用改端口）。

**还没做的**：审核详情（批量回放视图）没有接 gap（静态 `index11-data.js` 里没有 facts）；
真实模型编译结果需要 `OPENAI_BASE_URL`/`OPENAI_API_KEY` 才能生成，当前只验证了链条本身。

---

## 八、双身份与插件市场外壳（2026-12-08，P0）

把「规则审核台」拆成两个入口，共用同一套引擎与同一份规则原文，只是看得见的页面不同。

**入口与切换**

- 首次进入弹身份卡（`#role-modal`），也可 `?role=platform|merchant` 直连；选择写 `localStorage.o2.role`。
- 左上身份胶囊随时切换：**不刷新页面、不丢当前上下文**；若当前页该身份没有，就跳到这个身份上次待的页并提示。
- 每个身份各自记「上次在哪页」，`ROLES` 是唯一配置源（`nav` / `views` / `home`），不复制两套页面。

| 页面 | 平台 | 商家 |
| --- | --- | --- |
| 审核台（desk） | 可进（抽检视角） | 主入口（自助过审） |
| 审核详情（64 单元对比参考答案） | 独有 | 不展示 |
| 版本对比（diff） | 变更评估 | 「新规对我影响」 |
| 插件市场（market） | 独有（管上下架） | 独有（装本地、申请上架） |
| 规则管理 / 构建任务 / Policy | 独有 | 不展示 |
| SOP | 治理口径 | 申报口径 |

**插件市场（P0 外壳，不执行插件代码）**

- 双注册表：平台 `registry/platform.json`，商家 `registry/tenants/<tenant>/registry.json`；两边**能改但不联动**——商家停用某个插件，平台库里那条仍 `enabled: true`（已实测）。
- 上传：商家侧选 `manifest.json`（+ 可选入口文件），服务端做声明校验后落到
  `registry/tenants/<tenant>/uploads/<plugin>/<version>/`，默认 `local_only`，只在本机生效。
- 校验项：`plugin_id` 命名空间小写、`kind ∈ plugin/connector/skill`、semver、权限白名单、
  `writes/outputs` 不得出现 `label` / `applicability` / `policy_params`（红线）、plugin 必须声明 `entry: module:function`。
- 申请上架：本地条目转 `pending` 并写入平台申请队列；平台在「上架申请」里通过/驳回（可填理由），
  通过才并入平台库并标「商家上架」。
- 演示：`一键载入示例插件` → 卡片出现「申请上架」→ 切平台 → 上架申请 → 通过。
- 审核台的「本次启用插件」只是会话胶囊，明示 *P0 插件不参与判定*。

**接口**（`index11_server.py`，除 registry 查询外均 POST）

```
GET  /api/registry?role=platform|merchant
POST /api/registry/toggle   {plugin_id, enabled, role}
POST /api/plugins/upload    {manifest, files[]}
POST /api/plugins/apply     {plugin_id}
POST /api/plugins/review    {plugin_id, decision: listed|rejected, reason?}
POST /api/registry/remove   {plugin_id}
```

`registry/` 是生成物（首次请求自动 `ensure()` 建目录），已加入 `.gitignore`；想从干净状态演示就删掉它。
前端看不到新接口时，先重启服务：`python3 -B index11_server.py --port 8770`。

## 九、模型配置与 token 用量（2026-12-08）

识图网关不再只能在启动前写环境变量：平台身份多了「模型与用量」页，配完即生效，不用重启。

**配置**

- 页面字段：Base URL、模型名、API Key；保存写到 `config.local.json`（`0600`，已进 `.gitignore`），
  进程内同步 `os.environ`，`engine` 子进程直接继承。
- 环境变量优先：容器里注入了 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `O2_MODEL` 时，页面保存只落本地文件，
  `status` 里 `key_source=env`、`from_env=true`，不会覆盖组织方的注入。
- 密钥只回尾号（`****abcd`），页面与接口都不回全量；「清除密钥」只删本地文件，退回观察缓存。

**用量**

- 每次真实调用（识图、`--gaps` 措辞改写、`--compile` 编译、测试连接）都写一行到
  `var/model_usage.jsonl`：时间、模型、host、prompt/completion/total tokens、图片数、耗时、成败与错误类型。
  缓存回放不产生记录，所以没配网关时用量是 0，这是真实状态而不是漏记。
- 页面按本地日期算：今日 tokens（拆输入/输出）、今日请求、累计 tokens、失败率、近 7 日柱状图、
  最近 20 笔明细；「清空用量记录」只删账本。
- 可下钻：点「今日请求 / 累计 tokens / 累计失败」任意一张卡会切筛选并描边（今日 / 全部 / 只看失败）；
  点表格任意一行弹出该次调用的完整记录（时间、来源、网关、模型、成败、HTTP 状态、耗时、
  输入/输出/合计 tokens、附图数）；失败行额外显示红色错误块（错误类型 + HTTP 码 + 网关原文
  截断 300 字）与原始 JSON。只看失败时先给「失败分布」：按错误类型聚合次数、最近时间、HTTP 状态。
- 注意：`max_tokens=4096` 是上限，不等于实际消耗；账本记的是网关返回的 `usage` 字段。

**接口**

```
GET  /api/model             配置状态（密钥尾号）+ 用量汇总
POST /api/model/config      {base_url, model, api_key} / {clear_key:true}
POST /api/model/test        发一次最小请求，返回延迟、回复与本次 tokens
GET  /api/model/usage?filter=all|today|failed  最近 200 条明细（倒序，供下钻）
POST /api/model/usage/clear 清空本地账本
```

---

## 十、数据看板（2026-12-08）

同一个视图、两套切法，都从 64 单元实测现算，不是两套假数据。

| | 平台（治理视角） | 商家（自助视角） |
| --- | --- | --- |
| 关注 | 规则在怎么拦人、卡在哪 | 我这批过几个、被谁拦、补什么 |
| 主图 | 结论堆叠条 + 与参考答案一致率 | pass 环（35.9%） |
| 规则 | 命中 Top 8（reject/ambiguous/pass 三段） | 我被哪条规则拦（只算 reject） |
| 原因 | 原因码分布（绿=规则不适用直接 pass） | reject 原因 → 该改什么 |
| 缺口 | 证据 9 / 规则 2，规则缺口标「等口径」 | ambiguous 清单：补哪一件、补什么、几条 |
| 其他 | 耗时分布（中位 9.7s / P90 20.3s）、数据口径卡 | 演示批次标注、规则缺口提示 |

口径与边界：

- 数据源固定为 `output/runs/公开集64单元_deepseek-flash_预测.jsonl` + `audit_gold.jsonl` +
  `公开集64单元_gaps.jsonl`（`infer --gaps` 侧车，11 条）+ `artifacts/engine/policy.json` 的规则标题；
  文件缺失就显示空态，不补假数；
- 页面标注这是**公开开发集复盘**、不是平台全量流水；商家侧是同一批数据的商家视角，接真实店铺后换流水；
- 缺口条目按「规则 + 缺项」合并计数（同一规则 3.0/3.1 版本不拆开），避免清单里同一件事重复出现；
- 聚合在 `dashboard.py`，按文件 mtime 缓存；接口 `GET /api/metrics`，前端 `renderCharts()` 按角色渲染；
- 三段都可点：平台点堆叠条或图例、商家点环或图例，下钻到该结论的单元明细（单元 ID / 规则 / 理由，
  平台额外标「参考结论」不一致，商家标「补什么」）。

自测：`python3 -B test_dashboard.py`（10 项：分布合计、分桶合计、缺口分类、标题回落、无 NaN 等）。

**还没做的**：真实店铺流水与按天趋势（需要多批次数据）；看板暂不含插件启用对结论的影响（P0 插件不参与判定）。

---

## 十一、审核件产品化：从「工具」到「审核件」（2026-12-08）

这一轮把审核台从一次性的表单，收成有状态、可回溯的商家主线。六处改动都在 `index11.html`，后端复用
`case_store.py` / `/api/cases`（每次审核自动落一件，件号不变、可多次 run）。

**1. 商家首页 = 我的审核件**

- `view-mycases`：卡片列表 + 筛选「全部 / — / ambiguous / pass / reject / closed」，结论只用赛题三类英文 label；
- 一个件一张卡：型号 · 场景名、规则+版本、日期、材料数、一句「为什么/怎么改」；
- 数据来自两处：服务端件库 `/api/cases?limit=100` 与公开集 64 件演示批次；没有件号时用单元 ID，
  并在页脚明确标「演示批次」；
- 审核台降级为「＋ 新建提交」，从列表右上角进入；提交成功自动回到列表（新件先显示 —，完成后落结论）。

**2. 结论卡两个动作**

- **补证重审**：`retryCase()` 带同一件号（真实件 `DS.caseId`）或同一单元回审核台，
  申报字段回填、已上传材料与上次结论不清空；顶部显示「补证重审 · 上次结论 · 同一件」条；
- **查看规则原文**：`reason code → SOP 条款 → 原文逐字` 三跳弹层。第 1 跳给原因码中文解释，
  第 2 跳展开该版 `policy.sop` 的实际步骤，第 3 跳逐字渲染 `policy.text` 与可执行参数（未定义项明确「不得自补」）。

**3. 看板可下钻到件**

- 平台侧「规则命中 Top 8」每条可点 → 按规则过滤出单元列表 → 点单元进「审核详情」；
- 商家侧「被哪条规则拦」同样可点 → 单元列表 → 点件打开该件的抽屉（不跳走）；
- 原有的结论段下钻（pass/reject/ambiguous）保留，单元行也可点。

**4. 版本对比接自己的件**

- 我的审核件页顶部「新规对我影响」卡：`B001 v3.0→3.1`，门槛 `100→80 mm`，
  直接算「我的 N 件里 M 件会翻」，可一键过滤出这 M 件；
- 平台「版本对比」页同一张卡换成「这 64 个单元里 2 个会翻」，并可跳到第一件详情；
- 口径：只对 B001 的尺寸门槛做两版推算（`edge < 100` vs `edge < 80`），其余规则未改版不参与；
  页面标注「按公开开发集现算，不是线上流水」。

**5. 砍导航**

- 商家侧只留三项：我的审核件 / 提交审核 / 规则要求；数据看板、插件市场收进「设置」，
  我的审核件页头也留一个「数据看板 ›」入口；不再出现平台作业页；
- 平台侧按「作业（审核·抽检 / 审核详情 / 版本对比 / 批量审核）→ 洞察（数据看板 / 模型与用量）→
  治理（规则管理 / 构建任务 / SOP / 插件市场）」三组重排。

**6. 审核等待的异步体感**

- 提交后立即在右栏出现阶段条：`识图中 → 判定中 → 装配解释`，带已用秒数与进度线；
- 同时「开始审核」按钮右侧显示当前阶段，避免用户滚到材料区看不到右栏；
- 阶段按真实节点推进（产物加载 → 判定 → 装配），不是假动画；P90 约 20s 的等待有反馈。

**验证**：JS 抽取 `node --check` 通过；Playwright（系统 Chrome headless）跑通商家列表/抽屉/结案/重开/
补证回填/三跳弹层/看板下钻、平台规则条下钻到详情、版本影响卡、提交后落件；两侧 0 pageerror。

**已知边界**：真实多租户鉴权、插件参与判定仍未做；服务端件的「—」依赖提交后立即刷新列表，
跨设备同步要等真实件库接入；演示批次的结案/重开只写本机 localStorage。

## 十二、后端：件库接口、实时看板与缺口账本（2026-12-08）

上一节讲的是商家侧的件体验；这一节是它背后的接口、双源看板与缺口账本。

**件库接口**

- 件目录 `cases/C-YYYYMMDD-NNNN/`：`assets/` 存材料（sha256 指纹）、`runs/<run_id>/prediction.jsonl + gaps.jsonl` 存每次结论快照，不参与五命令算分。
- 状态机 `submitted → audited → needs_evidence / closed`，补证、重审、结案都记在同一件的 `history`。
- 不传 `rule_ids` 时按申报条件（market/category/power_mode 等）自动路由适用规则，商家不用自己选规则。
- **成本护栏**：通用规则对任何商品都 applicable，全量 62 条等于一张图重复识图几十次。默认只跑首发 12 条（B001 + 通用包装规则），返回 `coverage.truncated=true`；要全量显式传 `all=true`。单次识图超时默认 60s（`O2_OBSERVE_TIMEOUT`），一条卡住不会拖死整单。

```
POST /api/cases                        建件（declaration + materials）
POST /api/cases/<id>/audit             跑判定矩阵（rule_ids 可选，all=true 全量）
POST /api/cases/<id>/rerun             补证后只重跑受影响的规则
POST /api/cases/<id>/close|reopen      结案 / 重开
GET  /api/cases?status=&rule=&day=     列表（含 stats）
GET  /api/cases/<id>                   详情：每次 run 的结论、缺口、用量、材料指纹
GET  /api/cases/stats                  实时聚合（状态、判定分布、缺口热点、按规则花费）
```

**看板双源（口径隔离）**

`GET /api/metrics` 现在返回 `{...baseline, live}`：基线仍是 64 单元 + 参考答案；`live` 把每件最新 run 拆成"每条规则一行"同形聚合。页面顶部两个 tab：`演示批次 · 64 单元` / `本机实时 · N 条 · M 件`。

- 实时件没有参考答案，**一致率恒为空**，页面只显示"不做一致率比对"，不把 live 混进基线分子分母。
- 刚审完一件，`live` 的数字立刻变：这是演示时最直观的一秒。缓存键包含 `cases/` 目录数与最新 mtime，不会出现"审完不动"。

**缺口账本**

```
GET  /api/gaps?role=platform|merchant   按规则聚"最难判 Top N" + 按件列"补什么"
POST /api/gaps/feedback                 导出 output/iterate_feedback_*.json
```

- 平台侧"最难判"= `unknown + ambiguous + rule_gap` 加权排序，不是按出现次数；
- 证据缺口（补材料能解）与规则缺口（等平台给口径）分开计；
- 导出只写现象、补件建议与来源件数，`threshold` 与措辞留空——阈值必须人工确认后写回，不让模型自补。

**用量维度**

- `var/model_usage.jsonl` 每行在服务端注入 `O2_CASE_ID / O2_RUN_ID`，一笔调用能回到具体件与具体 run；
- 规则级 tokens 按"本次 run 总 tokens ÷ 判定条数"分摊，页面标"估算"，不假装是单条规则的实测值。


## 十三、材料摄取、申报导入与双模型路由（2026-12-08）

这一节讲「提交审核」页最近一次改的四件事，都原地改在 `index11.html` / `index11_server.py`，
新材料层单独放在 `ingest.py`。

**1. 材料不再只收 PNG / JPEG**

- 前端接受图片 / PDF / ZIP：图片 5MB，PDF、ZIP 单份 20MB，最多 6 份；非图片先显示 `PDF` / `ZIP` 占位块。
- 服务端 `ingest.expand_materials()` 统一展开：PDF 用 PyMuPDF 逐页渲染 160dpi（缺库退 `pdftoppm`），
  ZIP 递归取出图片/PDF（跳过 `__MACOSX`、`._*`），HEIC 在 macOS 走 `sips` 转 PNG。上限：
  单文件 20MB、单次 12 张图、ZIP 60 条目 / 120MB 未压缩、PDF 6 页；超出的写进 `ingest.notes` 并逐条告知，不静默丢。
- 每张图带 `material_id` / `page_index` / 来源文件，证据若指向压缩包或 PDF，会回挂到 `mid-p<页>` 或该包第一张子图，
  结论里的图片链接回退到 `materials_meta` 的 `/cases/<id>/assets/...`，前端不会再因为容器 id 找不到图。
- `sniff()` 先看扩展名再看 PK 魔数，避免 XLSX 被误当 ZIP 展开。

**2. 申报信息可以直接导文件**

- 「导入申报文件」调用 `POST /api/declaration/parse`，支持 Word、Excel、PDF、图片、CSV、TSV、JSON 和文本。PDF 优先读取文字层，扫描件和图片可通过 OCR 或视觉模型提取字段。
- 字段按《元数据字段字典》做中英别名映射（市场 / 类别 / 供电方式 / 申报型号 / 包装最长边 / `scenario.*`），
  布尔词与 `_mm/_cm/_ml` 自动转类型；对不上的列放 `unmapped` 原样列出，不硬塞。
- 前端只回填认得出来的框，其余合并进「材料观察（JSON）」，并在卡片底部写明「已导入 N 个字段（XLSX）」与未识别列。

**3. 双模型：识图归识图，文本归文本**

- `model_settings.py` 改成两档配置（`schema=model-profiles-1`）：`vision` 写 `OPENAI_*` / `O2_MODEL`，
  `text` 写 `O2_TEXT_*`；文本档没配时 `inherited=true`，直接复用识图网关的地址与密钥。
- 路由固定为「有图走视觉、纯文本走文本、文本没配回落视觉」：`call_json(profile, prompt, images)` 按有没有图决定，
  不靠模型自己猜；理想中的「模型自己判断」没有做，因为多一次判断就多一次延迟和一次失败点。
- 模型页拆成「模型路由」说明 + 「网关配置（识图模型）」+「文本模型」三张卡；选「跟随识图模型」时地址与密钥输入框置灰，
  避免以为存了两份。页面顶部状态直接写「识图 就绪 · 文本 回落识图 / 就绪 / 未配」。
- 两个档各自能做「测试连接」：视觉档要求回 `{"see_image":true}`，文本档要求回合法 JSON；调用都进 `var/model_usage.jsonl`。

**4. 提交页减负：去掉步骤条，申报信息可收起**

- 顶部那排 `01 提交材料 / 02 材料 / 03 申报信息 / 04 结论` 只是装饰：点了不跳、也不反映状态，已整块删掉，
  现在从标题直接进材料卡，纵向空间留给结果栏。
- 申报信息卡改成「一行摘要 + 可展开」：填完或导入后自动收成
  `2026-12-08 · Q · 桌面灯 · QL-DL2024A · 边 90mm` 一行，右侧留「展开修改」；提交成功后也自动收起。
- 卡片底部显示导入的字段数和无法匹配的列。空申报可直接提交，审核基准日期默认取当天。
- 商家首次进入默认填当天为审核基准日期，少一次手动输入。

**5. 「本次启用插件」只留开关，不再列插件清单**

- 去掉下面那排 chip（包括 `skill` 类型的那几个）——那里列的是内置连接器，不是本次可勾的评估插件，放着只会误导。
- 现在卡片只有两个方框勾选（证据依据 / 结论质量）+ 一句「不勾 = 本次不参与」+ 一个「＋ 上传插件」。
- 上传走弹窗：`manifest.json`（必填）+ 入口 `.py`（可选）→ `POST /api/plugins/upload`，落本机库；
  要上架仍需去「插件市场」提交申请，由平台审。商家身份也保留这张卡（之前被整块隐藏，等于商家看不到自己在用什么插件）。

**验证**：`ingest` 离线跑通「图片 + PDF + ZIP + txt」混合输入（6 张图，notes 正确）；
XLSX / CSV / JSON 三种申报都能映射到字段且不误填；服务端 `/api/policy/audit` 用 ZIP + 手工事实返回
`reject · applicable · requirement_not_met`（申报型号与包装型号不符，符合预期）；Playwright（系统 Chrome）
跑过上传 ZIP、导入 XLSX、勾选切换、上传插件弹窗与模型页两档，0 pageerror；`node --check` 与 `py_compile` 通过。

**边界**：扫描版 PDF 默认处理前 6 页。12 张图的上限是成本护栏，
要放宽改 `ingest.MAX_IMAGES`，但一批图会按规则条数重复识图，token 会线性涨。

---

## 十四、材料体检与待办清单（2026-12-08）

判定之前补了一层「材料本身行不行」的闸。原来商家传完只能等结论，材料糊了、缺页、申报没填，
结果都是事后才知道；现在上传先出体检，不用等判定就能改。红线没动：这一层只产问题和动作，
不产 label / applicability / policy_params，13 字段一个都没多。

**1. 三层检查，能本地算的不花模型钱（`precheck.py`）**

- 本地指标：最短边（`low_res`）、拉普拉斯方差（`blur`）、均值与方差（`glare`）、
  SHA-256 完全相同（`duplicate`）。阈值走 `O2_PRECHECK_*` 环境变量，换设备不用改代码。
- 模型复看：一次调用把整批图归类（`label_closeup` / `certificate` / `packaging_front` …）并挑出
  「文字读不出」的图；只补本地判断不了的部分，不覆盖本地结论。
- 完整性：必需材料从每条规则的 `sop.material_scope` 与 `source_quotes` 反推（62 条里 16 条要证明、
  20 条要包装实拍、16 条要标签特写），再对上材料类型；申报字段缺哪几个单独列。

**2. 降级是明说的，不假装做过识别**

- 网关没配 / 欠费 / 鉴权失败 → `mode=local`、`role_source=none`，只报本地能确认的问题，
  并在页面写明「识图网关这次没用上」；认不出材料类型时**不报缺件**，避免误伤。
- 4xx（欠费、鉴权）一次即熔断 10 分钟，后续体检 40 ms 内返回，不再每条都白等一次超时。
- 顺带修了 `observe` 的重试策略：400/401/402/403 不再 sleep 后重试两轮。欠费时单条审核从
  9.8 s 降到 1.55 s，批量也不再用几十次无效请求拖住整单。

**3. 待办单（`tasks`）：动作 + 目标图 + 解决哪几条规则**

```json
[{"id":"t1","kind":"material","action":"重拍该区域特写","why":"mat-3 · 清晰度分 42，明显失焦",
  "hint":"镜头离文字 20cm 内，先点屏幕对焦到文字再拍","blocking":true,
  "target":{"material_id":"mat-3","page":1,"bbox":null,"url":"/api/cases/C-.../assets/mat-3.png"},
  "resolves":[]}]
```

来源三处：材料问题（按闭集问题码映射动作）、缺材料 / 缺申报字段、引擎的 `gap`（只收
`can_resolve=true` 的证据缺口）。同一动作被多条规则提到时合成一条，规则号并进 `resolves`。

**4. 接口与页面**

- `POST /api/precheck`：`{materials, metadata, rule_keys?, model?}` → 体检 + 待办，不建件、不判定。
  商家点「开始审核」时先调它，结果立刻上屏，判定继续在后台跑。
- `POST /api/policy/audit` 与 `POST /api/cases/<id>/audit` 的返回都多两个侧车：`precheck`、`tasks`。
  商家提交页在判定矩阵上方、平台审核台在结论卡之后各渲染「材料体检」「待办清单」两块。
- 页面点击「看图」直接开材料原图；没有 url 的（还没建件）只列动作，不给假链接。

**验证**：64 张公开图批量体检 93 ms（本地，5 张图）；`/api/precheck` 网关欠费时 577 ms 返回
`mode=local` 并写明原因，第二次 41 ms（熔断）；Playwright 跑通商家提交页与平台审核台的
`材料体检 → 判定矩阵` 全流程，两块卡都在，0 pageerror；`node --check`、`py_compile` 通过。

**边界**：模型复看最多 8 张缩略图（900px），不为体检重复传原图；`blur` 阈值是按公开集调的，
换拍摄设备要重扫一遍；`bbox` 目前只在模型复看给出时才有，本地指标不给框；一次体检 + 一次判定
等于两次识图，要省 token 可设 `O2_PRECHECK_MODEL=0` 只做本地检查。

## 十六、统一待办清单 + 只重跑受影响规则（2026-12-09）

**要解决的问题**：结果页原来是两张卡——「材料体检」说图片糊、「待办清单」说缺什么，
商家要自己对读；改完之后只能整单重跑，12 条规则再花一遍识图钱。

**合并**：`precheck.merge_tasks(pre, gaps)` 把体检待办和判定缺口并成一张清单。
证据缺口在 `analyze` 阶段已经进 tasks，这一步只做归一化、去重和排序：
`identity`（缺同一唯一标识）→ `material`（重拍/换图）→ `gap`（补证据）→ `missing`（补申报）。
同一动作只留一条，规则号并进 `resolves`。`POST /api/cases/<id>/audit` 与单件结果接口都多返回 `todo`。

**局部重跑**：`POST /api/cases/<id>/audit` 支持 `{"rule_ids": ["R005@3.0"], "merge": true}`。
服务端把这几条的新结果并回上一份完整预测（`runs/<run>/prediction.jsonl`），
矩阵仍是一整张，历史里保留一次完整运行；`coverage` 里会带 `merged: true` 与 `rerun` 条数。
页面在待办卡右上角出「只重跑这 N 条」，规则号取自 `todo[].resolves`；没有可重跑规则时不显示按钮。

**实测**（`C-20261209-0006`，12 条矩阵）：只传 `R005@3.0` 重跑，返回 `matrix` 仍是 12 条，
`coverage = {applicable:1, ran:1, merged:true, rerun:12}`，R005 结论被替换，其余 11 条不动；
耗时只花这一条的识图。

**边界**：材料问题（重拍/换图）目前不带规则号——`precheck` 只能看到图，不知道哪条规则会用到它，
所以这类待办不触发按钮；等到下一次整单或按规则补跑时再带上。局部重跑不重算路由，
规则号来自上次矩阵，申报条件变了要整单重跑。

## 十七 侧栏命名（2026-12-09）

- 平台「审核详情」改名「公开集结果」：这个入口看的是公开开发集 64 单元，不是本机的审核记录。页面标题随标签页切换（公开集结果 / 审核历史），从侧栏进入时优先落公开集结果（无数据才退回审核历史）。
- 商家侧同名页改名「审核历史」，避免与平台公开集混淆。
- 看板、使用说明里指向旧名字的文案同步改掉。
- 分组仍按 作业 / 洞察 / 治理；按运营三件事归并为「审核与复核」「规则与发布」「质量监控」，以及商家侧把批量重跑 / 待补 / 新规影响收进提交记录与规则页，留到下一轮，不在今晚改。
