# E7 · ProofRoutine 1.0.0rc7 研究接入

此包面向本地受控实验。沿用 E6 的协议 1、表结构 1、可选宿主和既有默认路径。新增接口全部显式启用。阅读 README.md、ADAPTER.md、E6-PATCH.md，复核来源和 SHA-256，在新目录解压。在已有 Python 3.12.7 独立环境中测试，完整依赖参考 environment.lock。基础示例只另需 cryptography。无需下载模型、原始试题或演示包。不要把正式业务原件、密钥或生产数据库放进示例。

~~~powershell
Get-FileHash -Algorithm SHA256 .\proofroutine-e7.zip
Get-Content .\proofroutine-e7.zip.sha256
# 校验一致后，使用全新目录
Expand-Archive -LiteralPath .\proofroutine-e7.zip -DestinationPath .\e7
Set-Location .\e7
python -B -m phase6.example
python -B -m phase6.intake phase6/external.json ../proofroutine-e7.zip
~~~

第一条 Python 命令临时建立目录、验卡、激活、重启、暂停并重新验证。应见 product 为 pear、publishable 为 False、两版不同、external 为 False。作者手写调整，签发和检查者为内部角色。第二条以空模板演示缺项，应为 pending。示例只读写临时目录。更换旧版本请先停止写入，在副本试跑，原目录和原包单独保留。若回退，停止 E7 并回到 E6 及其停止时的副本，不向旧版导入新卡。

## 新业务最小流程

按 phase6/example.py 的顺序操作。受信宿主持有 Store、时钟、授权和签认方。Agent 只能看到公开观察和限定动作。域名、业务版本及工作区需独立。示例中的固定时钟和临时私钥不可直接用于长期任务。

1. 注册 portable.Domain，给出旧步骤、允许修改的步骤、公开事实集合、纯本地执行函数。输入为含 facts 与 input 的对象。facts 须恰好等于注册字段集合，值用字符串、整数或布尔。执行器只接收步骤和载荷，必须拒绝未登记操作。更换业务语义或解释器必须升级域版本。禁止任意脚本、任意文件和 URL。
2. 按 workspace 示例将四个主体的授权分开，注入独立签发公钥。每份签名见 train 中的 seal。origin 绑定原件族，track 和 scope 来自 Learning，expires 按宿主时钟。宿主须自行确保来源独立、可见字段无答案、用途合法、证据未撤回。失效立即撤销，不能只等到期。
3. 可用 session.diagnose 接本地模型。respond(messages) 只返回一个 JSON 字符串，手册和历史须脱敏。inspect 接收载荷并只返回可展示片段，query 只查一次授权并给出布尔 authorized，accept 仅比对练习结果。输入与回调由宿主验证，模型不能持有回调或验证密钥。授权前不得把受限信息放到公开历史。6 轮、2 次有限试跑，300 秒过期，调用超时另由宿主执行。session.relations 仅对预先批准的 2 至 6 个数值字段提出关系候选，属于程序归纳。新字段先经宿主登记、更新域版本并验证。不能自动扩大权限。
4. 将签名练习反例和原始轨迹交 Learning.propose。只有 revise 提案进入此步，重试、补证和暂缓分列。作者及宿主额外修正要分别登记。旧法仍成功、修改冗余、私有条件或过期证据均不准入。review 由另一人或受控独验器在至少两份正例、一个近例、一个旧例上对拍。所有来源独立，旧例及近例不应命中新条件。验卡缺项不可激活。发布角色仅用 Registry.activate 激活已通过的版本。
5. export 输出当前版本签名引用，原账本中的资格仍须有效。在同一受信工作区的新进程用 preview 重新选卡，结果只用于比对。不得跨租户复制权限。读历史记录不能恢复权限。可靠反证调用 Registry.withdraw 后立即暂缓，失效后须显式 restart=True 从原版开始并重新提供独验证据。嵌套修订应细化当前有效范围，不相干的独立业务使用其他域。
6. rules.Contract 校验证据与时点，ScopeMemory 是一次实验内的局部停用表。跨进程需要 E6 的 Inbox、Dependencies、Recovery 和 Desk 日志。active.select 的 value 仅用于小规模模拟，停止条件含预算、截止和已排除的可能性。未授予真实购买、写入或发送能力。

## 旁路与独立验收

- shadow.Shadow 只接收独立的 shadow/ 工作区、无执行保护器的 Journal 和两个不同签名者。角色为 witness、operator、scorer、auditor。按 observe → compare → score → report 执行。snapshot 固定 input、cache、approvals、negative 和整数 budget，时间统一。两个局部函数分别收到副本，返回 status、choice、attempts、queries、product。运行失败保留未配对到件及独立原因日志。禁止回调产生外部效果。签名和材料由受信宿主保管，报告中的粗机会数还须复核合法替代选择。
- shadow.totals 根据到件编号和费用记录计算首次转正与覆盖留出窗口的持续转正。reserve_from 为保留窗口首件的零起始下标。费用包括 ref、arm、category、orders、incurred、unit、basis、amount。使用不重复凭据和整数最小单位，公共支出只记一次，发生当单入账。按 COSTS 全类别登记，真实、实测、换算、模拟分开。无依据填 unknown，缺项或未知时不签收益。
- 将 phase6/external.json 复制到自己的独立记录目录，填写实际安装包摘要、未参与开发的接入者、不同的审核人、环境、变更行数、分钟数、十步材料、帮助、失败及权限。authorization、holdout、review_record、metrics、tools、costs 各填 artifact 相对路径与 sha256，步骤也须绑定实物。不得引用目录外文件。运行 python -B -m phase6.intake 记录文件路径 安装包路径。即便 ready-for-independent-review 也只代表材料可交独立审核。正式 G10 须人工复核原件、无核心改动、独立性、成本、效果和接入范围。
- 解压包不含训练、评分答案、对照组排序或外部业务材料。phase6/lab.py 和 closed.py 仅供声明式教学流程及签名封存回放，离线包不检验上线时的撤回，所有结果均不得交付。正式研究脚本、来源清单、原始输出与外部待验条件见项目 phase6 目录。
