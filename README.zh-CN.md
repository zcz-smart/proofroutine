# ProofRoutine · 验习

**让 AI Agent 保存经过独立验证、重启后还能复用的办事方法。**

办对一次先留下候选卡。另一份独立任务也由同一方法唯一通过，卡才写进本地 SQLite。重启后可以先试已验卡，交付前仍以当前单据为准。v1.0.0 带 CSV 导入和文档归档两个可复现示例。

[English](README.md) · [验收与复现](docs/verification.md) · [版本变更](CHANGELOG.md) · [分发说明](DISTRIBUTION.md) · [Apache-2.0 许可证](LICENSE)

> **最新研究版** · [ProofRoutine E8（1.0.0rc8）](research/e8/README.zh-CN.md) 支持查证后重新判断、独立验卡和关模型复用。[下载 E8](https://github.com/zcz-smart/proofroutine/releases/tag/e8-1.0.0rc8)。下方快速入门继续使用稳定版 v1.0.0。

[![38 秒演示，从 CSV 导入到独立验卡，再到重启 Codex 后复用已验经验](docs/assets/proofroutine-csv-demo.gif)](docs/assets/proofroutine-csv-demo.mp4)

*演示取自真实 Codex CLI 会话，使用合成 CSV，已剪去等待。*

## 先用 Python 跑通

实测环境为 Windows PowerShell 和 Python 3.12。纯 Python 演示无需安装第三方包，也无需账号或 API 密钥。

到 GitHub 仓库的 **Releases → v1.0.0 → Assets** 下载 `agent-experience-v1.0.0.zip` 和 `agent-experience-v1.0.0.zip.sha256`，放在同一目录。已经拿到源码仓库的读者可以直接在源码根目录执行第二段。

```powershell
$archive = (Resolve-Path .\agent-experience-v1.0.0.zip).Path
$expected = (Get-Content -Raw "$archive.sha256" -Encoding ascii).Trim().Split()[0]
$actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
if ($actual -ine $expected) { throw 'Release checksum mismatch' }
$package = Join-Path (Get-Location).Path 'proofroutine-1.0.0'
if (Test-Path -LiteralPath $package) { throw 'Choose a fresh extraction directory' }
Expand-Archive -LiteralPath $archive -DestinationPath $package
Set-Location -LiteralPath $package
```

```powershell
$demo = Join-Path (Get-Location).Path 'proofroutine-demo'
python -B -E -m release_v1.server --workspace $demo setup-demo
foreach ($domain in @('csv', 'filing')) {
    python -B -E -m release_v1.server --workspace $demo process $domain demo practice
    python -B -E -m release_v1.server --workspace $demo review $domain demo practice review
    python -B -E -m release_v1.server --workspace $demo process $domain demo reuse
    python -B -E -m release_v1.server --workspace $demo explain $domain demo reuse
}
python -B -E examples/verify.py csv reuse (Join-Path $demo 'outbox/csv/reuse.csv')
python -B -E examples/verify.py filing reuse (Join-Path $demo 'outbox/filing/reuse')
```

验卡会返回 `status: verified`，下一次进程会返回 `decision.used_card: practice`。两个检查器分别核对 5 行 CSV 和 3 个归档文件。重复演示时，把 `setup-demo` 的工作目录换成新的空目录。

## 接到 Codex

在解压目录创建 Python 虚拟环境，用该环境的 Python 执行 `python -m pip install -r requirements-mcp.txt`。确认 `codex login status` 显示已登录，再复制 [本地 MCP 配置](codex-mcp.example.toml)，替换 Python、解压目录和新演示工作目录这三个绝对路径，重启 Codex。建议按 [逐步验卡和复用](README.md#connect-to-codex) 一次发一条工具请求。也可以使用双会话自动演示。自动演示会实际启动 Codex CLI，可能消耗账号额度。

## v1.0 支持的工作

CSV 从 `delivery.csv` 读取候选，用买方提供的 `buyer.json` 核对。归档按 `intake.json` 和候选文档办理，用审批方提供的 `manifest.json` 核对目标路径与文件摘要。使用自己的业务数据时，由接入方提供可信证据，并在处理期间保持文件不变。

可靠反例能暂停旧卡。同一任务重发不会重复交付。账本保存在本机，托管 Codex 模型仍会收到工具结果，其中可能包含对账细节。首版验证的是两个本地适配器和单写入者工作区。其他领域需要各自的可执行候选和独立验收方式。[详细验收范围](docs/verification.md)
