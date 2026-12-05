# Agent entry

Read `docs/PRODUCT_STANDARD.md` before changing the product boundary. The first version is a
single-user local Python/pytest regression bench. Do not add fake login, team roles, a hosted
multi-tenant claim, arbitrary shell execution, or a model-triggered run.

## 新项目商用交付

立项、实现、界面和发布遵循 docs/PRODUCT_STANDARD.md。
开工前确定首版任务、结果物、参考仓和差异，记录两个参考来源。
用自有空仓与原创实现，禁止 fork、导入上游历史或复制整仓。
先提交站点地图和桌面及手机方案，落实产品独立的工作台、功能入口和账户页。
接入自带模型的 AI 助手和真实业务草稿。用 CI 或用户记录说明跨页主流程和隔离结果。
开发交付无需跑本地测试，禁止使用开发者、作者、仓库或团队的真实模型 Key 验收助手。
变更标准时记录版本与日期，按新版复核下一条重要业务流程。

## Local rules

- The runner is a resource-limited subprocess, not a security sandbox.
- A run must bind test version, source snapshot, command and idempotency key.
- The model may only choose registered read tools; it cannot execute pytest or arbitrary files.
- The only applicable red/green pair is the same test version on the defect and fixed snapshots.
- Keep old tags and accepted repositories unchanged. New versions get new numbers.
