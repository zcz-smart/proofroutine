# ProofRoutine E8 · Research preview 1.0.0rc8

[简体中文](README.zh-CN.md) · [Download](https://github.com/zcz-smart/proofroutine/releases/tag/e8-1.0.0rc8) · [Runtime](runtime/) · [Stable v1.0.0](../../README.md)

An agent can check whether an old procedure still works, propose a limited change when it fails and name the observable conditions for reuse. A separate reviewer tests the proposal on new examples, similar counterexamples and old tasks. Once a method is approved, another session can reuse it with the exploration model switched off.

## Run the checks from a checkout

Use Python 3.12 on Windows. Start at the repository root. The tests use fixed responses and local fixtures. They need no model account, GPU or business data.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: cryptography==46.0.7
.\.venv\Scripts\python.exe -B -X utf8 research/e8/verify.py
~~~

The script checks 129 member digests, rebuilds the complete 130-file release ZIP, checks its SHA-256, then runs 28 inherited tests, 19 E8 tests and a restart/withdrawal example in a temporary extraction. Use `--build-only --output proofroutine-e8.zip` for a standard-library-only rebuild into a new file.

## Run the downloaded package

Download `proofroutine-e8.zip` and its `.sha256` companion into a new directory. Run these commands there.

~~~powershell
$expected = ((Get-Content .\proofroutine-e8.zip.sha256 -Raw) -split '\s+')[0]
if ((Get-FileHash .\proofroutine-e8.zip -Algorithm SHA256).Hash -ne $expected) { throw 'SHA-256 mismatch' }
Expand-Archive .\proofroutine-e8.zip .\e8
Set-Location .\e8
python -m venv ..\.venv
..\.venv\Scripts\python.exe -m pip install --only-binary=:all: cryptography==46.0.7
..\.venv\Scripts\python.exe -B -m phase6.example
~~~

The example trains a small local procedure, reopens the database and exercises withdrawal and requalification. It uses the registry inherited from E7. For the E8 decision interface see [tests/test_e8.py](tests/test_e8.py) and [the integration guide in Chinese](runtime/PATCH.md). Use a new workspace. The host supplies permitted operations, authorizations, independent evidence and model responses. Offline replay cannot authorize publication. The optional demo archive is only needed for the older CSV and filing examples.

## What the research established

In the second controlled trial, the model proposed four changes and three passed independent checks. With the exploration model off, those changes solved 6 of 8 new exceptions. Across 48 decisions derived from eight held-out sources, the old procedure scored 40, the model-assisted system 46 and a hand-ranked program 48. The first trial produced no approved model proposal. These numbers include correct holds. They do not establish production reliability.

The optional sampling policy missed 14 cases of unannounced change before reliable counterevidence. It remains opt-in. A retrospective pilot on 36 public package versions showed no cost advantage. External onboarding and actual business returns remain unverified.

The local engineering suite passed 216 tests and 24 separate interruption scenarios. This preview ships the runtime, a 47-test subset and a reproducible build check. The research answer keys, raw experiment logs, external archives, model weights and credentials stay outside the release. See [license and data scope](runtime/LICENSES.md). The compatibility layer retains Apache-2.0. The research additions carry no separate redistribution grant in this snapshot.
