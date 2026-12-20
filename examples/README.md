# Duale AI Python SDK examples

Before you run these examples, get what [Before you begin](../README.md#before-you-begin) lists.

## Set up the examples

Use a [supported Python version](../README.md#install). Clone the repository, install the checkout in a virtual
environment, and set your Agent Identity API token:

```bash
git clone https://github.com/dualeai/dualeai-python.git
cd dualeai-python
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
export DUALEAI_TOKEN=dualeai_your_provisioned_token_here
```

Instead of the `export`, copy `.env.example` to `.env` in the repository root and set each variable there. Set
`DUALEAI_ENDPOINT` when your administrator gives you another API origin.

## Run an example

Duale AI bills the time of each Task that an example submits, and your model provider bills the Task's model calls.
Ctrl+C stops the script. A Task it already submitted runs to its outcome.

| Example | What it shows | Also needs |
| --- | --- | --- |
| [`streaming_minimal.py`](streaming_minimal.py) | Print a streamed answer in order, then the final result | None |
| [`streaming_web_ui_pattern.py`](streaming_web_ui_pattern.py) | Keep the ordered answer and the stream status apart for a web UI | None |
| [`continuation_demo.py`](continuation_demo.py) | Continue a Task and validate the continuation's result | None |
| [`tool_execution.py`](tool_execution.py) | Publish one Tool and run it in a Task that the same SDK instance submits | [`DUALEAI_AGENT_ID`](#run-the-tool-examples) |
| [`simple_agent.py`](simple_agent.py) | Publish a Tool and keep it available until you press Ctrl+C | [`DUALEAI_AGENT_ID`](#run-the-tool-examples) |
| [`inventory_agent.py`](inventory_agent.py) | Declare sync and async Tools, make one safe to call again, and redact a secret from a Tool error | [`DUALEAI_AGENT_ID`](#run-the-tool-examples) |
| [`document_upload.py`](document_upload.py) | Upload one document, wait until it is readable, and submit it with a Task | `DUALEAI_TENANT_ID`, [`DUALEAI_AGENT_ID`](#run-the-tool-examples), a synthetic file of a [supported type](https://duale.ai/en/docs/libraries/limits#what-one-file-can-be), [Library permissions](#run-the-document-examples) |
| [`library_management.py`](library_management.py) | Create a Library, upload a document to it, and read both back | `DUALEAI_TENANT_ID`, [Library permissions](#run-the-document-examples) |

Run each example from the repository root:

```bash
python examples/streaming_minimal.py
```

## Order and replace streamed content

`response.stream()` yields chunks in arrival order, so put them in answer order yourself.
[Streaming answers](https://duale.ai/en/docs/sdk/streaming) gives the rule: each restart of the answer starts a higher
`generation`, so keep the highest one and order its chunks by `sequence`. [`streaming_minimal.py`](streaming_minimal.py)
applies the rule and reprints the text when a late chunk or a new generation changes it.
[`streaming_web_ui_pattern.py`](streaming_web_ui_pattern.py) keeps the ordered text in UI state, and both scripts end
with `await response.model()`, whose value is the result to keep.

## Run the Tool examples

Each Tool example publishes its Tools for your token's Agent Identity and replaces every SDK Tool already published for
it. Use the token of an Agent Identity reserved for the examples, ask your administrator for its ID, set
`DUALEAI_AGENT_ID` to it, and run:

```bash
python examples/tool_execution.py
```

[SDK Tool serving](https://duale.ai/en/docs/sdk/tools) explains how each Tool Call reaches your function.

## Run the document examples

Ask your administrator for your Tenant's ID, and set `DUALEAI_TENANT_ID` to it. Each document example needs
`library:upload` on the Tenant, which every Agent Identity holds by default. Each also needs `library:write` and
`library:read` on the path of the Library it creates:

- `document_upload.py` creates its Library under `agent/<DUALEAI_AGENT_ID>/task/`, where your token's Agent Identity
  holds both by default.
- `library_management.py` creates its Library under `examples/library-management/`. Ask your administrator to grant
  your Agent Identity `library:write` and `library:read` on `library:examples/library-management/*`.

Before you run them, choose who deletes each example's Library: a person with `library:delete` and a
[passkey or security-key sign-in](https://duale.ai/en/docs/libraries/access#what-each-action-allows) in the Dashboard.

Run the document examples:

```bash
python examples/document_upload.py path/to/synthetic-document.pdf
python examples/library_management.py
```

Each example leaves its Library and document, and prints the Library's ID.

## Project links

- [Package README](../README.md)
- [SDK documentation](https://duale.ai/en/docs/sdk)
- [SDK troubleshooting](https://duale.ai/en/docs/sdk/troubleshooting)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy)
