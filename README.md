<img align="right" src="docs/assets/proofroutine-logo.png" width="104" height="104" alt="ProofRoutine logo, two overlapping cards and a mint checkmark">

# ProofRoutine · 验习

**Evidence-backed procedural memory for AI agents.**

ProofRoutine saves a way of doing a task only after it passes an independent check on a second task. The next session can try that method first and still check the new result against current evidence. Cards and decision history live in local SQLite.

[简体中文](README.zh-CN.md) · [Verification](docs/verification.md) · [Changelog](CHANGELOG.md) · [Distribution](DISTRIBUTION.md) · [Apache-2.0](LICENSE)

> **New research preview** · [ProofRoutine E8 (1.0.0rc8)](research/e8/) adds evidence-based reconsideration, independently reviewed revisions and frozen replay. [Download E8](https://github.com/zcz-smart/proofroutine/releases/tag/e8-1.0.0rc8). The quickstart below uses stable v1.0.0.

[![38-second demo showing CSV import, independent review, and card reuse in a new Codex session](docs/assets/proofroutine-csv-demo.gif)](docs/assets/proofroutine-csv-demo.mp4)

*Real Codex CLI tool results on a synthetic CSV sample. Waiting time was shortened for the replay.*

## Quickstart

Run the CSV import and document filing examples with Python alone. This path uses Python 3.12 and was verified on Windows PowerShell. It needs no account, API key, or installed Python packages.

### 1. Download and extract

In **Releases → v1.0.0 → Assets**, download `agent-experience-v1.0.0.zip` and `agent-experience-v1.0.0.zip.sha256` to one folder. Choose the named portable ZIP under Assets. GitHub also lists automatically generated source archives. If you have already checked out the source repository, open PowerShell at its root and continue to step 2.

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

### 2. Verify and reuse a card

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

`review` returns `status: verified`. The fresh `process` invocation returns `decision.used_card: practice`. The verifier checks 5 CSV rows and 3 archived files. The databases are `state/csv.sqlite3` and `state/filing.sqlite3` inside the demo workspace. To repeat the walkthrough, point `setup-demo` at a new or empty directory.

## Connect to Codex

Install the MCP dependency in a virtual environment and use a signed-in Codex CLI. Choose a new demo workspace. Hosted model calls may use account quota.

```powershell
python -m venv .venv
$experiencePython = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $experiencePython -m pip install -r .\requirements-mcp.txt
& $experiencePython -m pip check
codex login status
$package = (Get-Location).Path
$codexDemo = Join-Path $package 'codex-demo'
& $experiencePython -B -E -m release_v1.server --workspace $codexDemo setup-demo
```

Add [the stdio configuration](codex-mcp.example.toml) to your Codex settings with your Python, package and `$codexDemo` absolute paths, then restart Codex. The example approves only the three named local tools. Remove their `approval_mode` entries if you prefer individual prompts. [Codex MCP setup](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

For each `domain` (`csv` and `filing`), send one request at a time and check the result before continuing. Use `business=demo` for every call.

| When | Request | Expected result |
| --- | --- | --- |
| Before restart | `process_delivery` with `delivery=practice` | `candidate_id: practice` |
| Before restart | `review_candidate` with `candidate_id=practice` and `review_delivery=review` | `status: verified` |
| New Codex session with the same workspace | `process_delivery` with `delivery=reuse` | `decision.used_card: practice` |
| After reuse | `explain_delivery` with `delivery=reuse` | Recorded reasons and evidence |

To run the bundled harness instead, use a new workspace and an unused evidence directory. The harness opens two independent Codex sessions and checks all planned tool calls and output files. If the model ends a turn early, the harness reports the missing calls. Continue with individual requests or start a new smoke run in a fresh workspace.

```powershell
$smokeDemo = Join-Path $package 'codex-smoke-demo'
& $experiencePython -B -E -m release_v1.server --workspace $smokeDemo setup-demo
& $experiencePython -B -E -m release_v1.codex_cli_smoke --package $package --workspace $smokeDemo --output (Join-Path $package 'codex-evidence') --https --model gpt-6-luna
```

On an unmodified extraction, append `--archive $archive` to check the exact ZIP against the files being executed. The model name in this command is the one used in the release verification.

## What the examples are checking

![Task files meet independent proof, then a verified card is filed and reused on a later task](docs/assets/proofroutine-workflow.png)

| Adapter | Task input | Independent evidence | Product |
| --- | --- | --- | --- |
| CSV | `delivery.csv` | Buyer orders in `buyer.json` | Normalized CSV |
| Filing | Candidate document folders and `intake.json` | Approved paths and SHA-256 digests in `manifest.json` | Verified directory |

`process_delivery` checks the current task before publishing. `review_candidate` activates a card only if the same method is the unique passing candidate on two distinct tasks. `explain_delivery` shows the guard, attempts, validation evidence and card disposition. Missing or inconclusive evidence can hold a delivery. A reliable counterexample can suspend a card. A repeat submission can recover the original outcome without publishing twice.

## v1.0 scope

- The two included adapters and local single-writer workspaces are the supported scope. Inputs should stay unchanged while a task runs. Independent evidence must come from the corresponding buyer or approval source.
- ProofRoutine learns among the provided routes. New domains need an adapter for the candidate operations and the independent result check. The examples verify functionality on synthetic inputs and real files. Time and cost savings in production require a separate comparison.
- SQLite is local. With a hosted Codex session, tool responses can contain reconciliation evidence sent to the model host. Use the local Python entry point when that data must stay on the machine.
- Source-checkout smoke tests and the hosted Codex demo have distinct prerequisites. [See the verification table](docs/verification.md).

When reporting a problem, include the ZIP SHA-256, Python and Codex versions if relevant, and a synthetic reproduction. Remove original business records, personal paths, account details and credentials from reports.
