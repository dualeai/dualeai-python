# Examples of the Duale AI Python SDK

The examples need what [Before you begin](../README.md#before-you-begin) lists, except `serve_tools/try.py`, which needs no account.

## Set up the examples

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```bash
git clone https://github.com/dualeai/dualeai-python.git
cd dualeai-python
uv run examples/serve_tools/try.py
```

For the others, set these in each terminal:

```bash
export DUALEAI_TOKEN=dualeai_your_token_here
export DUALEAI_AGENT_ID=your-agent-id
```

Set `DUALEAI_ENDPOINT` too when your administrator gives you another address, and `DUALEAI_TRUSTED_ROOTS_FILE` when they give you a root public key file.

## Run an example

Duale AI bills the time of each live Task, and your model provider its model calls. Ctrl+C ends the example, but a Task that Duale AI accepted goes on to its end.

Each example names its packages at its top, so uv installs them and runs it:

```bash
uv run examples/streaming_minimal.py
```

| Example                                                      | What it shows                                                                         | Also needs                                                       |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| [`streaming_minimal.py`](streaming_minimal.py)               | Print an answer while it is written                                                   | Nothing                                                          |
| [`streaming_web_ui_pattern.py`](streaming_web_ui_pattern.py) | Keep the text and the status of an answer apart, as a screen shows them               | Nothing                                                          |
| [`continuation_demo.py`](continuation_demo.py)               | Continue a Task, and get a typed result from the second one                           | Nothing                                                          |
| [`tool_execution.py`](tool_execution.py)                     | Let a Task call one of your functions                                                 | [An Agent of its own](#run-the-tool-examples)                    |
| [`inventory_agent.py`](inventory_agent.py)                   | Declare several Tools, make one safe to call twice, and keep a secret out of an error | [An Agent of its own](#run-the-tool-examples)                    |
| [`serve_tools/`](serve_tools)                                | Serve a Tool to every Task of an Agent, check who asks, and try the Tool by hand      | [An Agent of its own](#run-the-tool-examples)                    |
| [`document_upload.py`](document_upload.py)                   | Send a file with a Task                                                               | [A file](#run-the-document-examples)                             |
| [`library_management.py`](library_management.py)             | Create a Library, add a document, and read both back                                  | Nothing                                                          |
| [`follow_task.py`](follow_task.py)                           | Follow a Task from a web page, with FastAPI                                           | [Your sign-in, to put it online](#follow-a-task-from-a-web-page) |

## Run the Tool examples

An SDK Tool Host, or host, is a running process that provides SDK Tools. Every Task of an Agent sees the Tools of all its hosts, so an example beside your production would mix test data with real calls. First, ask your administrator for an Agent that serves only the examples, with its own token.

The folder [`serve_tools/`](serve_tools) has a host that serves every Task:

| File                               | What it is                                                          |
| ---------------------------------- | ------------------------------------------------------------------- |
| [`tools.py`](serve_tools/tools.py) | The Tool, which gives the state of an order only to who may read it |
| [`try.py`](serve_tools/try.py)     | Calls the Tool by hand, without a token or a Task                   |
| [`host.py`](serve_tools/host.py)   | The host, until Ctrl+C                                              |
| [`ask.py`](serve_tools/ask.py)     | Another process, which delegates a Task and declares no Tool        |

Start two hosts, each in a terminal of its own:

```bash
uv run examples/serve_tools/host.py
```

Then ask in a third terminal:

```bash
uv run examples/serve_tools/ask.py
```

One of the two hosts logs the call. Stop this host with Ctrl+C, and ask again: the other one answers.

## Run the document examples

Each document example creates a Library that the service account supplied with your Agent can already use. Only a person can delete this Library, in the Dashboard.

`document_upload.py` takes the path of a file of a [supported kind](https://duale.ai/en/docs/libraries/limits#what-one-file-can-be):

```bash
uv run examples/document_upload.py path/to/file.pdf
```

## Follow a Task from a web page

The page asks a question, then shows the answer while it is written, also after a reload. Its server holds the token, chooses the Task ID, and checks who owns a Task before it opens it. It also saves each answer, because Duale AI gives it back for 30 days only.

**Before you put it online, put your own sign-in in `signed_in_person()`,** and your own database in the place of `answers`. Until then, the server trusts every request that names `localhost`, which anybody can write, and shows others only the page.

Run the server and open `http://localhost:8000`:

```bash
uv run examples/follow_task.py
```

## Project links

- [Package README](../README.md)
- [SDK documentation](https://duale.ai/en/docs/sdk)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy)
