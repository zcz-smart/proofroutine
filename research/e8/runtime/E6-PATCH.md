# ProofRoutine E6 · 1.0.0rc6 · 2026-12-12

沿用 [E5 升级说明](E5-PATCH.md)。使用受信宿主、权威工作库与同一递增时钟，停写备份后整体升级，勿混用旧写方。

## X04　冻结执行

- learning.bridges.run 默认 mode="replay"。历史答案带有 mode 与 publishable=False，只可回查。实时使用由授权宿主调用 export_live(registry, actor, secret, catalog_digest, issuer) 签出当前版本。私钥留在授权方。
- 接手宿主以受信公钥、签名清单及 mode="live", registry=当前业务登记库, actor=办件身份 调用 run。每单前后均重查资格，实时重新读取证据。无有效资格返回 held。旧清单、换业务或离线回放不提供发布资格。必须由宿主接到当前权威登记库，禁止用历史备份充当在线授权源。
- 经 frozen_cards 导入的发布包卡用于交付时，Dependencies(j, registry=reg, actor=operator) 须与登记库共用业务及工作库连接。Recovery.review 与实际发送前的 Publication.validate 分别核对。重新批准后必须重新导出、建立对应的新依赖图及新审批，旧图不继承新资格。原版本失效时可用 ReleaseLearning.propose(..., restart=True) 从首次启用前的受信方法重新提案，重新独验、启用。禁止重放原审批来恢复旧版本。

## X05　查询与结算

- continuity.planning.coordinate 仅作预测及预留。重送无可执行路线，原预测放在 prediction。新用户意图或报价须新请求号，先处理旧号的预留与未知效果。
- 只通过 execute_query(account, actor, request, offer, clock, send) 调用受信适配器。执行前由宿主提供当前真实报价、授权和时钟。send(request, offer) 应按请求号幂等，接收方须独立检查报价和时限。发送前持久化占用记录，重送不再调用。外部返回或异常均不可自动推断已扣款或免费。
- 使用 expire_queries(account, actor, now) 清理尚未发出且已无时间完成的预留。已尝试、超时或旧版缺少发送记录的请求须先对账。已发请求凭核实的供应方回执调用 Account.settle_query(actor, uid, offer, trigger, amount, reference, occurred_at=事件时刻)。request 按实际请求时刻，valid-reply 按有效回复发生时刻。截止后才发生的事件不得新扣款。迟到的有效历史账可补登，确定未扣款用 void，金额 0。无证据时保留预留。
- E5 旧预测不重新执行，不凭缺少发送标志释放。存量账仅由受信支付适配器持原始凭据按旧 settle 对账。上述能力限本机隔离测试，不提供外部付费授权。
