# Distribution

## E8 research preview

[Research runtime and checks](research/e8/) · [Prerelease assets](https://github.com/zcz-smart/proofroutine/releases/tag/e8-1.0.0rc8)

Use `proofroutine-e8.zip` with its matching SHA-256 file. The optional `proofroutine-e1-demo.zip` contains the same synthetic inputs as the stable examples. Extract it separately and copy only the examples folder. The original [E8 license notes](research/e8/runtime/LICENSES.md) describe the Apache-2.0 compatibility layer and the scope of the research additions. This update preserves those terms and makes no separate redistribution grant for the new research code.

## Stable v1.0.0

The v1.0.0 portable asset is `agent-experience-v1.0.0.zip`. The companion `agent-experience-v1.0.0.zip.sha256` records the SHA-256 digest of the exact ZIP. Follow [the download and verification steps](README.md#1-download-and-extract).

The archive contains the validated Python runtime, sample inputs, a product verifier, the MCP configuration example, and the bundled installation guide. Its `SHA256SUMS` file lists the individual contents. The source repository has its own README, artwork and verification workflow.

The v1.0.0 source code, documentation and bundled synthetic examples use the Apache License, Version 2.0. The source tree and portable ZIP each include the full [LICENSE](LICENSE).

The Python-only workflow uses the standard library. The optional MCP workflow installs `mcp==2.3.0` and its dependencies through pip. The MCP SDK retains its own MIT license. [MCP SDK package and license](https://pypi.org/project/mcp/2.3.0/)
