# ProofRoutine E8 研究候选包

Windows 本机 Python 3.12.7，使用独立空目录。核对下载包 SHA-256，再解压并进入目录。无需源项目。基础 CSV、归档与兼容命令只需标准库。演示另解压 proofroutine-e1-demo.zip，仅复制 examples 文件夹到主包，勿覆盖主包的校验清单。使用全新测试工作区。

~~~powershell
python -B -m proofroutine.candidate.extensions
python -B -m proofroutine.compat --workspace ../demo-e setup-demo
python -B -m proofroutine.compat --workspace ../demo-e process csv demo practice
python -B -m proofroutine.compat --workspace ../demo-e review csv demo practice review
python -B -m proofroutine.compat --workspace ../demo-e process csv demo reuse
~~~

使用 --v11 时放在模块名之后并另用空目录。研究功能请在新虚拟环境安装 requirements-research.txt。MCP 另装 requirements-mcp.txt。完整复核环境见 environment.lock。依赖许可与数据范围见 LICENSES.md。运行 python -B example.py 检查受控接入。演示仅在本机运行，不需要凭证或在线模型。没有可用扩展时只使用基础路径。版本约束和开关见 ADAPTER.md。

[1.0.0rc8](PATCH.md)
