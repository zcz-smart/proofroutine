# Verification

## Apache-2.0 v1.0.0 archive

The portable ZIP with the [Apache-2.0 license](../LICENSE) has SHA-256 `cfc8f878918f2552e19d0ce4d11f3715015ff0893a0fef347e1b414c9c0dd4f2`. The archive and its `.sha256` sidecar refer to this build. The checksum for the earlier workspace ZIP is recorded below for provenance.

| Evidence | Verified scope for the Apache-2.0 build |
| --- | --- |
| License and archive identity | Two independent builds produced identical ZIPs. The `LICENSE` text matches the source tree. The Python files and sample data have the same bytes as in the original archive. |
| Local download and install | An anonymous local HTTP download matched the SHA-256 sidecar. All 137 entries, including the checksum manifest, extracted successfully. The MCP virtual environment passed its dependency check. |
| Python quickstart | The downloaded ZIP ran the README PowerShell examples in a fresh Python environment without pip or an API key. The verifiers checked five CSV rows and three filed documents in the reuse outputs. |
| Python and local MCP | On Windows with Python 3.12 and MCP SDK 2.3.0, both the source tree and the portable ZIP passed the CSV and filing smoke tests. Each MCP run used two fresh subprocesses for eight tool calls and checked the produced files. |
| Real Codex host | The exact licensed ZIP passed two independent Codex sessions with eight MCP calls, a server restart, and four independently checked outputs. A fresh Python process read the two SQLite databases from that Codex run and independently checked both products. |
| Fault and compatibility tests | A repeat submission did not publish a second result. Four forced stops around publication recovered. Two interrupted card reviews rolled back. CSV and filing ledgers from the earlier portable release remained read-only when inspected. |

## Original workspace verification

| Evidence | Verified scope |
| --- | --- |
| Original portable archive | `874c176eac7d956649682940b98966ec4d137b3945a8a9e27973af3484cb8658` (SHA-256), before the license was added. |
| Real Codex host | Windows, Python 3.12.7, Codex CLI `0.174.0-alpha.17`, GPT-6 Luna over HTTPS. The demo used two independent Codex sessions, eight MCP calls, and four independently checked synthetic outputs. |
| Python entry point | The two adapters could process, independently review, reopen, and reuse an admitted card. Python also read the same two SQLite databases produced by the Codex run. |
| Failure paths | In the original portable release, missing evidence held both domains, reliable contradictory evidence suspended the intended card, and repeated inputs avoided a second publication. Four forced stops before or after a publication rename recovered. Two interrupted card-admission transactions rolled back cleanly. |
| Older ledger inspection | Actual CSV and filing ledgers from the earlier portable release could be inspected read-only. Activating a new card requires the current v1 review. |

The original archive was also downloaded anonymously over local HTTP, checked against its SHA-256 sidecar and extracted in a fresh directory. Both local entry points passed independently. One hosted smoke attempt completed CSV reuse and ended before filing reuse. The harness detected the missing calls. A fresh retry using the original ZIP completed all eight calls across two Codex sessions. For manual use, the README lists one tool request at a time.

The hosted demo verifies functionality using synthetic inputs and real files. Real business time and cost savings need a matched comparison. The dependencies resolved by pip can change independently of the pinned MCP SDK. Windows 3.12 is the verified runtime scope.

## Re-run the standalone smoke test

From the source repository, the Windows Python 3.12 verification has a local path with no hosted credentials.

```powershell
python tests/smoke_release.py
```

For the exact portable asset, point the same script at the downloaded ZIP.

```powershell
python tests/smoke_release.py --package C:/path/to/agent-experience-v1.0.0.zip
```

To check real local stdio MCP in addition to Python, install [the MCP dependency](../README.md#connect-to-codex) in a virtual environment and invoke `tests/smoke_release.py --mcp` with that Python. This protocol check uses no model. The hosted Codex walkthrough uses the account and settings described in [the quickstart](../README.md#connect-to-codex).
