# ProofRoutine 协议 1

入口、操作版本、扩展依赖与默认级别见 operations.json。entry 中冒号左侧为 proofroutine 下的模块名，前缀 ! 表示从顶层包解析。只由可信宿主调用 Host.resolve，不接收使用方自定义导入路径。版本 1 的默认工作区仅开放本地受控办件，未配置生产接收器。

先运行 example.py。程序为一份换行格式转换任务建立输入、独立核验和本地确认。外部调用方只提交已公开字段，业务宿主负责可信时间、授权身份、密钥、操作白名单和接收端。严禁把数据库、评分真值、Python 回调与任意代码执行权交给提案者。

1. 以 proofroutine.candidate.adapter.Adapter 声明领域和版本 1。describe 返回级别及缺项。默认只读，只能生成本地预览和签认。current、confirmation 同时为真才可进入交付，仍要有可核当前事实和受控接收端。paid、asynchronous 只声明可选接口，不授予能力。需要时另接 Account、Inbox 和宿主授权。未知协议、操作和版本一律拒绝。
2. 以 contracts.Task 固定工作区、业务、领域、单号、版本、输入 SHA-256、独立来源族。seal 由签发方签名，绑定具体操作名及版本、合同与截止。Service.process 只调用登记的纯函数，复核人员用独立材料验证成品。核验失败返回 held。变更输入或合同须新版本，重复单不产生新效果。时间使用同一递增整数时钟，截止不包含端点。
3. 由宿主创建 Journal、Policy 与独立接收账本。Desk.take 接管，Service.stage 锁定任务和成品，Desk.send 提交前再次调用 Service.validate。示例只允许免费发件。超时先查原效果键，支持幂等时才可按原正文重试。两者都没有则转人工并保留预留。收件方代次、分项、整批能力必须明示。确认查询使用 receiver.query(effect)，检查任务、摘要与金额。不要在未知确认时改走其他通道。
4. 可信宿主通过 candidate.catalog.Host.resolve 按 T 编号获取固定操作，禁止把调用者提供的模块或对象当入口。基础配置只开放 T01–T03。研究配置显式 research=True，可选与旁路另用 enabled 白名单，disabled 优先。旁路使用独立 shadow/ 工作区、独立权限及数据目录，不接实际接收器。T12 另需安装所选框架。确认回收与对账须独立于新发件开关。
5. 建立新方法时使用 learning.workspace.Workspace 的 collect、propose_conditions、qualify_conditions、activate_conditions 或 learning.release.ReleaseLearning 的 propose、qualify 和 Registry.activate。独立测试正例、相邻反例、旧任务，禁止训练原件充当核验。Registry.current 只取有效版本，withdraw 停用，后续用新候选和新材料重新验卡。跨进程只交接签名清单、当前证明和封存任务，禁止传私钥。仅限已定义的操作词表，新的业务语义由接入者提供独立工具与验证器。
6. 外部接入需另有授权留出业务和独立审核。复制 external.json，记录原包摘要、环境、所有人工帮助、特殊代码、失败、每步记录及工时。使用 python -B -m proofroutine.candidate.external 记录文件 原始ZIP 核对完整性。材料齐备后仍须独立审阅，不会自动通过。
