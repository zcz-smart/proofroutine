# ProofRoutine E8 · 1.0.0rc8

研究扩展，全部显式启用。原有 E7 核心、接口和权限不变。请先核对安装包 SHA-256，在新目录解压，运行环境沿用 README.md 与 E7-PATCH.md。使用 Python 3.12.7 和 environment.lock。无内置模型、评分数据、收费或真实发布权限。可以执行 python -B -m phase6.example 验证权限、验卡、重启和撤回。

## 用法

1. 按 E7-PATCH.md 登记 portable.Domain 及其纯本地动作，明确谁有权签发、验卡和激活。宿主负责对提交给模型的可见事实、手册、失败原因和历史记录脱敏。不能把签名密钥、答案、唯一编号或未授权数据放进这些对象。不可信外部内容须先清理。
2. 以 phase7.reconsider.investigate 替换实验中的诊断回调。传 domain、job、history、previous_failure，命名参数包括 options、handbook、respond、query、accept、authorized、author。options 映射可修改步骤到有限字符串集合。respond 接收消息并返回原始 JSON 文本。query 是宿主验证过的本地许可回查，返回 authorized 布尔值。accept 仅校验本次练习输出，不返回正确答案。回调要设置独立超时，框架总时限在调用间检查。可选 feedback 用于明确标注的辅助练习。初次意图和最终决定分别见 first、decision，工具证据和模型原文见 trace。forced_hold 表示宿主拦截。只接受最初有授权或经许可回查授权的本地试跑。最多六轮、一次查询、两次改法试跑。
3. 将结果中的非空 proposal 与独立签名的当单反例、完整轨迹一起交 Learning.propose。核查反例的业务与来源绑定，不能凭一次试跑激活。再由独立 reviewer 对两正、一近、一旧的不同原件执行 Learning.review，只有通过的结果才能由另一角色激活。新接口只决定根方法的候选修订。后续层级及撤回应继续使用 E7 注册和重验流程。
4. phase7.workflows 提供两类只读实验工具。phase7.replay 只接受签名封存的离线方法，结果不可用于实时授权，撤回与重验回到当前账本处理。phase7.diagnosis 保留首版对照，不推荐作默认。
5. phase7.sampling.Checkpoints 是每条独立流的抽查建议。plan 不扣钱，不授权，预算不足也不代表可交。observe 只应使用当时已通过签认的结果，生产批次标识必须来自允许使用的现时元数据。新进程须从真实事件重建状态。高风险或已停用时无当单独验必须暂缓。保留原查询预算、回执、结算和停卡机制。此策略尚无跨场景全面优势，未替换默认配置。

项目中的 phase7/study.py、confirm.py、test_e8.py 为调用示例。测试使用固定响应检查程序行为，不能代替模型实测。回退时停止使用新扩展，回到原 E7 目录及其独立工作区。
