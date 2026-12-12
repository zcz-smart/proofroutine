# ProofRoutine E8 · 研究预发布版 1.0.0rc8

[English](README.md) · [下载与校验值](https://github.com/zcz-smart/proofroutine/releases/tag/e8-1.0.0rc8) · [运行源码](runtime/) · [稳定版 v1.0.0](../../README.zh-CN.md)

E8 让模型先看查证结果，再判断该重试、补证、暂缓还是修订。模型分别提出修改步骤和适用条件。独立验卡通过后，下次可以关掉探索模型，直接复用已验证的方法。

## 从仓库运行

在 Windows 的仓库根目录使用 Python 3.12。以下检查只用合成输入和固定响应，无需模型账号或 GPU。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: cryptography==46.0.7
.\.venv\Scripts\python.exe -B -X utf8 research/e8/verify.py
~~~

脚本逐项验证 129 个文件的摘要，连同清单一起重建 130 个文件的 ZIP，再核对整包 SHA-256。在临时目录运行 28 项继承测试、19 项 E8 测试和重启撤回示例。若只想重建安装包，可以追加 `--build-only --output proofroutine-e8.zip`，此时只需标准库且输出文件须尚不存在。

## 从下载包运行

把 `proofroutine-e8.zip` 及同名 `.sha256` 文件下载到空目录，在该目录运行以下命令。

~~~powershell
$expected = ((Get-Content .\proofroutine-e8.zip.sha256 -Raw) -split '\s+')[0]
if ((Get-FileHash .\proofroutine-e8.zip -Algorithm SHA256).Hash -ne $expected) { throw 'SHA-256 mismatch' }
Expand-Archive .\proofroutine-e8.zip .\e8
Set-Location .\e8
python -m venv ..\.venv
..\.venv\Scripts\python.exe -m pip install --only-binary=:all: cryptography==46.0.7
..\.venv\Scripts\python.exe -B -m phase6.example
~~~

示例用 E8 继承的注册接口演示本地验卡、重开账本、撤回及重新验卡。E8 的新增判断接口见[测试示例](tests/test_e8.py)和[接入说明](runtime/PATCH.md)。宿主应提供经过授权的操作、独立证据和模型回调。在单独工作区试用，离线回放不能给真实业务授权。只有运行旧 CSV 与归档示例时才需下载额外的合成输入包。

## 实验结果与限制

- 第一批模型没有形成合格经验。第二批换新原件，四个合同有三个通过独立验卡。关掉探索模型后，新方法解决 8 个真例外中的 6 个。8 个留出原件派生 48 次处置，旧流程答对 40 次，模型方案 46 次，人工设置排序的强程序 48 次。正确暂缓也计入正确处置。
- 新的抽查策略在完全静默的变化中仍有 14 次错放，发生在首次取得可靠反证前。该策略仍需显式启用。
- 36 次公开历史盘点未显示成本优势。正式业务回本和外部独立接入仍待验证。

本地整体验收通过 216 项测试，另通过 24 个中断恢复场景。公开版包含运行源码、其中 47 项接口测试与可复现的打包检查。原始实验日志、答案、外部归档、模型权重和凭证未随包发布。请参阅[原许可与数据范围](runtime/LICENSES.md)。兼容层保留 Apache-2.0，新增研究代码沿用原有说明，本次未另行授予再分发许可。
