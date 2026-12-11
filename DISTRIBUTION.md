# Distribution

The v1.0.0 portable asset is `agent-experience-v1.0.0.zip`. The companion `agent-experience-v1.0.0.zip.sha256` records the SHA-256 digest of the exact ZIP. Follow [the download and verification steps](README.md#1-download-and-extract).

The archive contains the validated Python runtime, sample inputs, a product verifier, the MCP configuration example, and the bundled installation guide. Its `SHA256SUMS` file lists the individual contents. The source repository has its own README, artwork and verification workflow.

The ProofRoutine source code, documentation and bundled synthetic examples use the Apache License, Version 2.0. The source tree and portable ZIP each include the full [LICENSE](LICENSE).

The Python-only workflow uses the standard library. The optional MCP workflow installs `mcp==2.3.0` and its dependencies through pip. The MCP SDK retains its own MIT license. [MCP SDK package and license](https://pypi.org/project/mcp/2.3.0/)
