# O2 AI 商品审核官 · 提交说明

把自然语言审核规则编译成可执行 policy，材料图片 → 结构化事实 → pass / reject / ambiguous，每条结论都带证据定位、规则版本和可回查的判定链。

## 30 秒跑起来

```bash
cd O2_提交包
python3 index11_server.py               # 默认 http://127.0.0.1:8770/
```

浏览器打开 `http://127.0.0.1:8770/`，审核页四步：选规则版本 → 加载产物 → 传图并填申报信息 → 开始审核。
**不需要任何模型密钥**：公开集样本命中随包分发的观察缓存，结论与在线识图一致；结论下方会标出「识图来源 / 引擎判定耗时」。

`审核详情` 里可点「只看不一致」，直接看本引擎与参考不一致的 3 个单元（R005 / R021 / R041）。

`插件配置` 有两个入口，别混：
- **查看离线报告**：读随包分发的 `report_data.js`（事前跑好的四个开关组合），用来对比「开关不同会差多少」。
- **运行评估（实时）**：把当前开关 POST 给本地服务，在隔离子进程里跑一遍 `plugins/evaluate_cli.py`，报告落 `output/runs/插件评测_实时_<时间>.json`，页面直接渲染调用次数、耗时、只读校验和 A/U/Q。交付包解压后不需要密钥也能跑（实测 165 ms，Q = 0.9556）。

## 目录

| 目录 | 内容 |
|---|---|
| `policy/` | 规则源（B001 两版 + R001–R060）、SOP 编译、五命令入口 `app.py`、识图 `engine/observe.py`、判定 `engine/decide.py` / `engine/generic.py`、62 条台账 JSON |
| `artifacts/` | 可执行产物：`engine/policy.json`（62 版）、`artifact_manifest.json`（哈希清单）、`.observe_cache/`（64 条真实识图结果） |
| `plugins/` | 评估插件：`quality`（质量分）、`evidence`（证据质量），入口 `offline evaluate_cli.py` |
| `index11.html` / `index11_server.py` | 正式前端与本地服务（`/api/health`、`/api/policy/builds`、`/api/policy/audit`、`/api/policy/batches`、`/api/policy/evaluate`） |
| `产品审核台/` | 数据生成脚本 `gen_data.py`、`gen_report_data.py` 与材料图 `assets/`（无界面） |
| `output/` | 实测报告、预测产物、B001 自测脚本与核对表、演示脚本 |
| `规则台账_62行判定口径补全.xlsx` | 62 条规则的建设台账（判定口径、事实字段、边界处理） |

## 五命令（协议 1.3.1）

```bash
cd policy
python3 -B app.py build    --rules <rules.jsonl> --config <config.json> --out <artifacts>
python3 -B app.py infer    --input <audit_inputs.jsonl> --artifacts <artifacts> --out <predictions.jsonl>
python3 -B app.py annotate --input <inputs.jsonl> --targets <targets.jsonl> --artifacts <artifacts> --out <annotations.jsonl>
python3 -B app.py iterate  --base <artifacts> --feedback <feedback.json> --input <repair.jsonl> --out <candidate>
python3 -B app.py evaluate --plugin quality --inputs <inputs.jsonl> --outputs <pred.jsonl> --references <ref.jsonl> --out <report.json>
```

`infer` 不带 `--facts` 时走真实识图；带 `--facts` 时用给定事实做离线回归（B001 自测就是这样跑）。

## 模型配置

OpenAI 兼容网关，任意支持图像输入的模型均可：

```bash
export OPENAI_BASE_URL=https://api.deepseek.com
export OPENAI_API_KEY=<key>
export O2_MODEL=deepseek-flash          # 未设置时回退 model_config.json
export O2_OBSERVE_CACHE=off             # 可选：关闭缓存，强制在线识图
```

已实测：`deepseek-flash`（单图最多 384 tokens，小字可读），公开集 64 单元 0 error。

不配密钥时：命中 `artifacts/.observe_cache/` 的图片直接回放事实，结论与在线识图完全一致；没见过的图片会明确报 `observation_gateway_not_configured`，不会编造事实。

## 已验证（都是实跑，不是估算）

| 项目 | 结果 |
|---|---|
| 公开开发集 64 单元（重建产物后） | 0 error / 0 invalid / 0 missing，**64/64 全对**（A = U = Q = 1.000，适用性 1.000） |
| 同一批的旧跑测 | `公开集64单元_含框回放_20261208.jsonl` 61/64（Q 0.9556）。差别来自产物是旧编译：`artifacts/engine/policy.json` 与 `policy/` 源码不一致，重建后 3 条判错消失（R005 / R021 / R041），旧跑测留在 `output/runs/` 可直接对比 |
| 无密钥回放一致性 | 清空 `OPENAI_*` 后 64/64 条 label + applicability + reason_code 与在线轮全同 |
| B001 自制 11 例 × 2 版 | 22/22（含作废章、设计稿、90mm 版本反转） |
| 规则回归 | 62 个构建条目、57 条 policy、205 条事实层断言通过 |
| 协议校验 | 输出全部通过 `contracts.py` 校验（无非法标签、无重复、无错版本） |
| 实时评估接口 | 交付包解压后 `POST /api/policy/evaluate` → 200、165 ms、`invocations {o2.quality:1, o2.evidence:1}`、Q = 0.9556、只读校验通过 |
| 证据带框率 | 223 条证据里 116 条带框（**52.0%**，改造前 5 条 = 2.2%）；与官方标注框平均 IoU 0.651、IoU≥0.5 占 87%；回填前后 64 单元结论与理由逐条不变 |
| 图片文字层 | 91 张去重图里 79 张转写出文字（12 张是刻意做旧/遮挡的样图，转不出字就如实留空）；证据核验覆盖 **0.507**、核验过支持率 **1.000**、无法核验 110 条（都是「同一标签」「未见作废章」这类判断型结论） |
| 上传即核验 | 审核详情上传新图 → 临时目录删除前跑 `o2.evidence`，3 条证据引用成立 1.000、文字层 3 条、命中 1.000 |
| 批量审核 | 64 单元缓存回放 0.36 s、0 错误、四档分布与主跑测一致；在线识图 2 单元 23.5 s |
| 群机器人推送 | 未配置时如实报 `还没填 webhook 地址`；飞书/企微报文已实现，真实群未验证 |

明细见 `output/O2_端到端识图实测_DeepSeek.md`。

## 结论怎么说话（给商家看的，不是给工程师看的）

三档结论只换词、不换判据；颜色只做辅助，不给每档配图标——`ambiguous` 不是系统出错，`reject` 也不是系统故障，红绿大色块在批量列表里只会变成噪音。

| 结论 | 页面上写 | 副标题（一句话） | 下一步 |
|---|---|---|---|
| `pass` | 通过 | 材料齐了，可进入上架流程 | 无需补件 |
| `reject` | 不通过（须改） | 按下面这条改完，再提交一次 | 规则级动作（如 B001：换同一张标签的实拍图） |
| `ambiguous` | 待补证（可再提交） | 不是不合格，补齐材料能再判 | 按「还差哪几张图」补拍 |
| `error` | 执行错误 | 材料没读出来，重传原图或整页 PDF | 重传 |

英文原值（`pass` / `reject` / `ambiguous`）只在结论块右侧留一行灰色小字，方便对工单和日志；列表、详情、批量摘要一律显示中文结论。缺证追问的标题也从「缺证追问」改成「还差哪几张图」。

## 批量审核与群推送

- **批量**：`POST /api/policy/batch-audit` 起一个后台任务（重复提交 409），`GET /api/policy/batch-status` 轮询进度；每单元按它自带的规则版本判，逐条写 `output/runs/批量审核_<时间戳>.jsonl`，跑完写同名 `.json` 摘要（四档计数 + 需要人看的条目）。
- **实测**：公开开发集 64 单元，观察缓存回放 **0.36 s** 跑完，24 通过 / 28 不通过 / 12 待补证 / 0 错误，与主跑测 `公开集64单元_重建后20261208.jsonl` 的分布完全一致；在线识图 **2 单元 23.5 s（约 11.7 s/单元）**，勾「在线识图」才会真调模型。
- **推送**：`POST /api/push/config` 存群机器人 webhook（`push.local.json`，已进 `.gitignore`），`POST /api/push/test` 发测试消息；飞书走 `{"msg_type":"text",...}`（可选 HMAC-SHA256 加签），企微走 `{"msgtype":"text",...}`。没填地址时接口明确回 `还没填 webhook 地址`，不假装发出去了。
- **未验证**：真实群未打通（没有拿到 webhook 地址），加签分支只是按官方算法实现了，没在真群上验过。

## 规则页怎么组织 / 商家从哪进

- 62 条规则按赛题库里的十类归组（F01 实拍证据完整性 … F10 适用条件与规则边界，各 6 条），B001 单列「基础规则」两个版本；类目用「全部 62 / 每类 6」的标签做筛选，版本用右侧下拉（全部 / 3.0 / 3.1）单独看。
- 商家角色进入就是「提交审核」页：选规则 → 传包装实拍图和证明文件 → 填申报型号，右侧直接出结论；「加载产物 / 手工录事实 / 插件开关」这些内部旋钮在商家侧收起，事实统一从图上提。
- 「提交记录」只列商家自己真提交的件（`C-` 件号），公开开发集的 64 个评估单元不进这里；空态给「去提交第一件」，结论用中文，点开能看证据和要补的图。

## 已知边界（不夸大）

- 公开集现在 64/64，但这是**公开开发集**，不是隐藏集；隐藏集 42 个目标我们拿不到，不能自评正式成绩。
- 那 3 条（R005 / R021 / R041）以前判错，根因是**产物编译比源码旧**：重建后同一批缓存事实就判对了，不是靠改规则凑分。旧跑测原样保留，随时可复算。
- 识图结果有波动：同一单元两次在线识图，个别字段可能不同（例如 R041 的两条结论会互换）。缓存固定了一次真实结果，便于复现。
- `annotate` 命令已实现并通过契约自测，但没有组织方的 42 个标注目标文件，因此**未产出正式标注结果**。
- 资源报告只有本轮实测的调用次数与耗时（64 次调用、约 18 分钟），未按组织方口径采集 token 账单。
- B001 的主视图裁切（C09）不加限制：规则原文只要求「包装上清晰展示」型号与编号，四边完整性属于 R001，不属本条，不用常识扩充规则。

## 证据框是怎么来的（不编坐标）

公开集参考答案的 evidence 带 `visible_facts[{text, bbox}]`，我们原来的 223 条证据只有 5 条有框。补法是单独一层定位，不动事实：

- `policy/engine/locate.py`：从证据文字里抽「图上该看到的字」当锚点（`QLAB-\d{6}`、`[A-Z]{1,6}-\d{2,8}`、日期），缓存键 = sha256(图片字节 + 排序后的锚点)。
- `tools/build_bbox_cache.py`：同一张图调一次定位模型，让它把**包含该文字的整行**框出来，落在 `policy/.bbox_cache/`（已随包分发，`artifacts/.bbox_cache/` 同内容）。
- `observe.py` 回放与在线两条路径都会 `locate.attach()`：缓存里有框才补，没有就留空，绝不用相邻框凑。

结果：带框 117/223 = 52.5%，剩下 106 条是判断型事实（如 `package.same_label = true`），图上没有可直接定位的文字，本就不该有框。定位模型用非推理模型（`deepseek-chat`），推理模型会把 token 全花在 reasoning 上返回空内容。

## 两个覆盖率不要混

`o2.evidence` 现在同时给三个数，分母不同：

| 指标 | 口径 | 当前值 |
|---|---|---|
| 核验覆盖率 `verification_coverage` | 真正核验过的证据 / 全部证据 | 0.507 |
| 已核验证据支持率 `grounded_rate` | 核验过的那部分里，图片内容确实支持结论的比例 | 1.000 |
| 证据带框率 `bbox_coverage` | 有合法定位框的证据 / 全部证据 | 0.520 |

**图片文字层**：位图没有文本层，所以先跑 `tools/build_ocr_cache.py`，一张图调一次视觉模型逐行转录，按图片 sha256 落 `policy/.ocr_cache/`（随包分发）。证据插件只读这份缓存，不联网：缓存里有字才去比编号/日期，没有就仍报 `unverifiable`。

**判断型结论不硬凑**：像「两字段位于同一标签框内」「未见作废章」这种，图上没有可逐字对上的字，一律记 `unverifiable`，不进支持率的分母。所以支持率的分母是**真核验过的那 113 条**，不是全部 223 条。

## 依赖

仅 Python 3.9+ 标准库（`python3 --version` 确认即可），无第三方包，`requirements.txt` 为空清单。
PDF 材料需要系统有 `pdftoppm`（poppler），公开集与自测集都是 PNG，不依赖它。
