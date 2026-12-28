# Examples of the Duale AI Python SDK

Before you run an example, get what [Before you begin](../README.md#before-you-begin) lists.

## Set up the examples

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```bash
git clone https://github.com/dualeai/dualeai-python.git
cd dualeai-python
export DUALEAI_TOKEN=dualeai_your_token_here
```

Set `DUALEAI_ENDPOINT` too when your administrator gives you another address.

## Run an example

The examples run live. Duale AI bills the time of each Task that they delegate, and your model provider bills its model calls. Ctrl+C ends the program, but a Task that Duale AI accepted goes on to its end.

Each example is one file that names its packages at its top, so uv installs them and runs it:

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
| [`document_upload.py`](document_upload.py)                   | Send a file with a Task                                                               | [A file](#run-the-document-examples)                             |
| [`library_management.py`](library_management.py)             | Create a Library, add a document, and read both back                                  | [A permission](#run-the-document-examples)                       |
| [`follow_task.py`](follow_task.py)                           | Follow a Task from a web page, with FastAPI                                           | [Your sign-in, to put it online](#follow-a-task-from-a-web-page) |

## Run the Tool examples

A Tool example replaces the Tools that any other program offers to the same Agent. So before you run one, ask your administrator for an Agent that serves only the examples, and use its token.

## Run the document examples

Each document example leaves a Library, which only a person can delete, in the Dashboard.

- **`document_upload.py`** takes the path of a file of a [supported kind](https://duale.ai/en/docs/libraries/limits#what-one-file-can-be). Your Agent can already use the Library that the example creates.

  ```bash
  uv run examples/document_upload.py path/to/file.pdf
  ```

- **`library_management.py`** creates its Library under `examples/library-management/`. Ask your administrator to grant your Agent `library:read` and `library:write` on `library:examples/library-management/*`.

## Follow a Task from a web page

The page asks a question, then shows the answer while it is written. Reload it: it opens the same Task again. Its server holds the token, chooses the Task ID, and checks who owns a Task before it opens it. It also saves each answer, because Duale AI gives it back for 30 days only.

**Before you put it online, put your own sign-in in `signed_in_person()`,** and your own database in the place of `answers`. Until then, the server answers 401 to a browser that comes by another name than `localhost`. That protects nothing: a request written by hand can give that name.

Run the server and open `http://localhost:8000`:

```bash
uv run examples/follow_task.py
```

## Project links

- [Package README](../README.md)
- [SDK documentation](https://duale.ai/en/docs/sdk)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy)
