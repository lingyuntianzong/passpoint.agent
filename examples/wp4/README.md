# WP4 · M07 学习档案与长期记忆

[LearnerMemory](../../astrometric/learner_memory.py) 实现独立的 SQLite 档案端口。可信入口先绑定学习者身份，再传递 ProfileAccess。档案 ID 由可信入口分配，同一档案固定题包 ID 和版本。同学习者的两门自编考试按独立档案读写。

## 运行模块样例

从本工作包目录执行，Python 3.12.14 已验证。

~~~powershell
python -B -X utf8 -m examples.wp4.demo
python -B -X utf8 -m unittest discover -s tests -p 'test_wp4*.py' -v
python -B -X utf8 -m unittest discover -s tests -p 'test_phase2_contracts.py' -v
python -B -X utf8 -m unittest discover -s tests -v
~~~

样例使用临时 SQLite、两门自编考试和评分替身。输出首次提交第 2 版，重新打开后按原事件读到第 2 版重复回执，计划历史版本为 1、2，实际测评活动日为 2026-11-30。按范围和批次读取到一条评分。跨考复用在默认、授权和撤销时各返回 0、1、0 条。模块测试 15 项、公共契约 9 项通过。全量 51 项中通过 50 项，本地受限 PDF 与审核资料缺席的基线用例跳过 1 项，最终运行失败 0 项。

## 档案、答题和进度端口

| 调用 | 存取边界 |
|---|---|
| create_profile(access, profile, pack, constraints, decision, state=None) | 第 1 版及档案元数据同事务登记。保存固定题包的题目 ID、范围、来源、合法选项、适用规则引用及满分。规则中的标准答案不落档。 |
| read_progress(access)、read_plan(access, version) | 读取最新类型化状态或固定版本的计划、理由和待确认日期。第 1 版之后以预期版本比较。保留事件原始记录，事后补记正数用时可解除活跃的漏学标记。 |
| register_batch(access, batch, issues)、register_practice(access, issue) | 保存内部批次、序号、目的、时间窗、最低独立题数及固定名单。测评名单和可信发题记录同事务写入。拒绝同档案重复独立发题和测评有效期内把同题另发作练习。日历窗含结束日。 |
| read_issue(access, attempt_id)、read_question_history(access, pack)、read_batch(access, batch_id) | 查询发题、固定名单和按题包汇总的已发题、题目曝光日期。端口只给可信调用方，学习者只接收上游按许可投影的题面。枚举批次可从发题结果里的 batch_id 获取。 |
| capture_answer(access, AnswerSubmission(attempt_id, answer), on)、read_captured_answer(access, attempt_id) | 可信宿主提供实际答题日。登记操作冻结有效期、用途、题目以及当时曝光。暂存作答不发布评分、诊断、活动日、进度或回执。重复捕获返回原可信输入，异载荷拒绝。截止日前的已捕获作答可以在截止后评分入库。 |
| record_exposure(access, attempt_id, on) | 可信入口取得已提交练习的反馈后，在披露答案前记曝光。一个档案的同一题共用最早曝光记录。同日操作按事务顺序判断，之后的曝光不会改变原作答。 |
| read_receipt(access, event) | 适用于 AnswerSubmission、StudyEvent 或 MissedDay。先校验归属，按事件类型、ID 和规范输入匹配已提交事件。作答使用已绑定发题 ID 和原始选项，显式空值表示未答。无提交返回空值，异载荷或跨类型拒绝。 |
| commit_progress(request)、commit_assessed_progress(request, batch_outcomes=...) | 事务原子保存约束、计划、状态、事件、评分及活跃诊断，可同时保存已关闭批次的结果。事件重放先匹配并回原应用版本，旧快照的修改拒绝。允许批次先按有效截止关闭，后来取得可信评分后保留原关闭日及批次并追加新版本。 |
| read_scoring_history(access, pack, focus_id, batch_id=None, through_version=None) | 返回足够重算的 ScoreResult、原批次及应用版次。可固定档案、题包、范围、批次和版次。未知版次、错范围和错版本明确拒绝。 |
| read_batch_outcome(access, batch_id, through_version=None)、read_assessment_activity_days(access, pack, through_version=None)、read_study_history(access, through_version=None) | 读取独立评分实际活动日以及批次和原学习事件。诊断证据截至日、评分入库日、用时与任务完成各有独立语义。活动日期只计有效独立评分。 |

提交通过 BEGIN IMMEDIATE 串行化同库的写事务，事件 ID 在档案范围内统一。两连接竞争同事件仅提交一次，抢占同版的不同事件最多一项成功，竞争同一道保留题仅一个批次完整登记。事务在批次结果写入时注入 SQLite 错误，先前版本、事件、分数和回执均保持原状。提交成功后模拟响应丢失，新连接直接读回原回执，过程中无需评分、诊断或规划服务。SQLite 故障沿用已有的核心错误映射。

## 授权、更正和恢复

- grant_reuse(target, source_profile_id, grant_id, mappings, on) 记录同学习者的两门不同考试、明确范围映射和授权日期。read_reusable_evidence(request) 返回来源范围、原证据引用、日期、源考试分值和授权引用。同一源范围同题重复授权只产生一条摘要。查看原作答须通过源档案，摘要不得用作目标考试独立测评。
- revoke_reuse(target, grant_id, on) 即时阻止该授权的后续读取。上游后续消费前需重新查有效授权。停止档案后暂停访问与复用。逻辑删除关闭读写、撤销相关复用授权并保留恢复数据。仅属主的可信请求可恢复。恢复后要重新授权复用。
- correct_progress(request, invalidate_attempt_ids=..., batch_outcomes=...) 通过新计划版记录状态修正以及可选的评分失效。调用方必须移除或更新已失效证据所支持的活跃诊断。旧计划及经授权的固定版历史仍可复核，旧回执保持。若未同时更新受影响的批次结果，当前查看该批次返回未知及 stale 标志，原关闭日仍可用于后续有效重算。

SQLite 应用 ID 与 user_version 继续采用第一阶段的值。扩展用独立的 memory_schema 记录布局版本，同事务添加 memory_* 表，并且不自动认领旧档案。验证从第一阶段 Store 构造旧库，SQLite 在线备份为两个临时副本，其中一个安装扩展并创建测试档案，另一个供回退。旧 Store 打开两副本并读回旧档案、事件和旧版计划，Python 新进程恢复第二阶段数据。未知版本或不完整扩展拒绝打开。SQLite 完整性及外键检查通过。

正式旧库尚待负责人评审后接入。回退前应核对是否已有第二阶段新增写入，恢复扩展前备份会失去这些写入。第一阶段 Store 可直接打开已验证的扩展副本并访问原有档案。当前逻辑删除可回退，未实现永久擦除、用户迁移或真实认证。数据库及备份包含作答与档案信息，文件访问委托本地可信宿主。

## 第三阶段接线待验

INT-01 使用按批次、范围和计划版固定的评分史，读取可信实际日期；WP2 根据规则计算批次完成和活跃诊断。INT-02 由 WP5 在依赖调用前查询 raw 事件回执，最终仍由原子提交防重。INT-03 由可信宿主绑定实际时钟并把发题、曝光和原版计划接至 WP5；WP3 使用真实历史计划以及活动日计算差异。对接需评审本说明中的内部端口及字段转换，以及同一计划安排下证据解释变化时的提交语义。
