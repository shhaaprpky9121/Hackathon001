# submissions/yiyao/sop

按日期归档的历史提交快照，**不参与当前开发**。

| 目录 | 状态 | 说明 |
|---|---|---|
| `2026-12-03/` | 已归档 | 62 条 policy 的初始提交版本；引擎与 SOP 目录已被主目录超越，不含识图 |

## 现行主目录

[`policy/`](../../../../policy/) —— 唯一维护中的实现：

- `app.py`：build / infer / annotate / iterate / evaluate 五命令（协议 1.3.1）
- `engine/observe.py`：按规则字段表调多模态网关识图 + 观察缓存回放
- `seed_cache.py`：把人工复核 facts 导入缓存作对照集
- `test_policies.py`：62 条构建 + 205 条事实层断言回归

新增或修改请落在 `policy/`，本目录只保留历史追溯用途。
