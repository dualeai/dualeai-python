# Security policy

**Report a vulnerability privately, either way:**

- [Private vulnerability report on GitHub](https://github.com/dualeai/dualeai-python/security/advisories/new), the preferred route.
- Email `contact+security@mail.duale.ai`, if you would rather not use GitHub.

**Do not open a public issue for a suspected vulnerability.** Give the version of `dualeai`, your version of Python, the smallest sample that shows the problem, and its effect. Use fake values: never send a real token, customer data, or the address that a file was sent to, because it holds a signature.

## Response timeline

- **48 hours**: initial acknowledgment
- **7 days**: assessment and action plan
- **90 days**: target for fix and coordinated disclosure

We keep you informed of the progress, and credit reporters who wish it.

### Coordinated disclosure

When a vulnerability needs a CVE identifier, we request one through GitHub. Advisories published this way reach the users of the package through Dependabot alerts and `pip-audit`.

### Third-party dependencies

Report a vulnerability in a dependency to that project. Tell us too when it affects users of this SDK, so that we can pin, patch, or advise.

## Supported versions

The latest version on PyPI gets the security fixes. The README lists the [supported versions of Python](README.md#before-you-begin).

## Scope

### In scope

- The SDK shows a service token, a Task's instructions or result, the values of a Tool Call, or an upload address in a log line or an error, or sends it to the wrong place.
- A Task, a file, or a credential that leaks from one client of `create_sdk()` to another one in the same process.
- A Tool Call whose `started_by`, `corrected_by`, or `task_id` is not the one that Duale AI sent.
- A defect in the authentication or the encryption of the SDK.
- An answer of Duale AI, or an input from a model, that makes the SDK run code, read or write a file, open an unexpected connection, or exhaust memory or the processor.
- A value from a visitor that makes `files` read the disk of your server, unless you made a `Path` of it.
- A published package that does not match this repository.

### Out of scope

- A defect of the Duale AI service that happens without this SDK. Send it to the email address above, and name the request that shows it.
- What your own function does when a Task calls it.
- The handlers that you give to the logger `dualeai`, and what they do with each line.

## What the SDK protects

- **Requests, results, and Tool Calls are encrypted end to end** between the SDK and Duale AI, on top of HTTPS. Files, and the request that signs the SDK in with your service token, use HTTPS alone. [End-to-end encryption](https://duale.ai/en/docs/security/end-to-end-encryption) says what a network observer still sees, and what the protection relies on.
- **Errors and log lines stay clean.** Those of the SDK never show a token, the text of a request, a result, or an upload address, with two exceptions: `TaskStoppedError` quotes the reason given to `stop()`, and a refused Tool Call shows the names that the model wrote in it, never the values. Of a token that Duale AI refuses, they show the last four characters. A line about a Tool Call names the Tool, who started the Task, the Task ID, and the call ID, never what the call holds. `ResultValidationError` keeps the result in its field `result`, and out of its text. An error of your own function goes to the log as it is.
- **Only a `Path` reads the disk.** A `str`, such as a name that a visitor sends, is refused. Duale AI receives the name of the file, never its folder. The SDK writes nothing to the disk.
- **A Tool gets checked input, and who started the Task.** The SDK checks what the model sends against the types of your function before it calls it. `started_by` comes from Duale AI, which verified it: the model never writes it. When the function raises, the model reads the name and the message of the error, never its cause or its traceback.
- **Answers are checked before use.** The SDK checks each answer of Duale AI against its schema, and skips the fields and events that it does not know, so an installed version keeps working.
- **The SDK connects only to Duale AI and the file storage it names,** through your proxy when the environment names one. It opens every connection itself, and listens on no port.

A crash reporter that keeps the local variables of each frame also keeps the requests and the results that they hold. The SDK keeps its token and the upload addresses out of its own variables, but your code holds your data. Turn that option off, or clean what it sends.

## Supply chain

The tests run on each push to `main`. The release workflow builds the wheel and the source distribution once, then publishes the same files on TestPyPI and on PyPI through Trusted Publishing. No password or PyPI token can publish them. Each GitHub Release carries the files and their SBOMs, in CycloneDX and SPDX.

Verify a version:

```bash
pip download --no-deps dualeai==<version>
# The wheel comes from a commit of this repository
gh attestation verify ./dualeai-<version>-py3-none-any.whl -R dualeai/dualeai-python
# PyPI received it from this repository
pypi-attestations verify pypi --repository https://github.com/dualeai/dualeai-python pypi:dualeai-<version>-py3-none-any.whl
```

Neither `pip` nor `uv` checks an attestation at install.
