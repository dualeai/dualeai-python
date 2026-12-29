# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.5.0", "fastapi~=0.115", "pydantic~=2.12", "uvicorn~=0.34"]
# ///
"""A page that delegates a Task and follows it: uv run examples/follow_task.py, then http://localhost:8000.

Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID. Before you put it online, put your own sign-in in `signed_in_person()`.
"""

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import uuid4

import uvicorn
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from dualeai import AgentResponse, TaskFailedError, TaskStoppedError, create_sdk

# It holds no token, and installs nothing. Reload it while the Agent works: it opens the same Task again.
PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Follow a Task</title>
<form><label>Question <input name="question" required></label> <button>Send</button></form>
<p id="answer" role="status" style="white-space: pre-wrap"></p>
<script type="module">
const answer = document.querySelector("#answer");
const failed = () => { answer.textContent = "No answer came. Ask again."; };

function follow(taskId) {
  const events = new EventSource("/tasks/" + taskId);
  events.onmessage = ({ data }) => { answer.textContent = JSON.parse(data); };
  events.onerror = () => { if (events.readyState === EventSource.CLOSED) failed(); };
  events.addEventListener("done", ({ data }) => {
    events.close();
    if (JSON.parse(data).status !== "completed") failed();
  });
}

document.querySelector("form").onsubmit = async (event) => {
  event.preventDefault();
  answer.textContent = "";
  const response = await fetch("/tasks", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ question: event.target.question.value }),
  });
  if (!response.ok) return failed();
  location.hash = await response.json();
  follow(location.hash.slice(1));
};
if (location.hash !== "") follow(location.hash.slice(1));
</script>
</html>"""

sdk = create_sdk()

answers: dict[str, str | None] = {}
"""Stands for your database: the answer of each Task that ended, or `None` when there is none."""


def signed_in_person(request: Request) -> str:
    """Put your own sign-in here: read the session of the request, and give the ID of its person.

    This one knows one person, and answers 401 to a browser that comes by another name than `localhost`. It protects
    nothing: a request written by hand can give that name.
    """
    if request.url.hostname != "localhost":
        raise HTTPException(401)
    return "person-1"


Person = Annotated[str, Depends(signed_in_person)]


def new_task_id(person_id: str) -> str:
    """Build the ID of a Task from the ID of the person, which must hold only letters, digits, `_` or `-`."""
    return f"{person_id}_{uuid4()}"


def owns_task(person_id: str, task_id: str) -> bool:
    """Whoever knows the ID of a Task could read it, so check its owner before you open it."""
    # All that stands before the random part: "ann" does not own the Tasks of "ann_marie".
    return task_id.rpartition("_")[0] == person_id


async def save_answer(task: AgentResponse) -> None:
    """Keep the answer: Duale AI gives it back for 30 days only.

    A server that stops meanwhile saves nothing. When yours starts, call this again, with `sdk.open_task(…)`, for each
    Task that has no answer in your database.
    """
    try:
        answers[task.task_id] = await task.result()
    except (TaskFailedError, TaskStoppedError):
        answers[task.task_id] = None


def saved_page(answer: str | None) -> str:
    """Write a saved answer as `to_sse()` does, so that the page reads both in the same way."""
    message = "" if answer is None else f"data: {json.dumps(answer)}\n\n"
    end = {"status": "failed" if answer is None else "completed"}
    return f"{message}event: done\ndata: {json.dumps(end)}\n\n"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    async with sdk:
        yield


app = FastAPI(lifespan=lifespan)


class Question(BaseModel):
    question: Annotated[str, Field(min_length=1, max_length=2_000)]


@app.get("/")
async def show_page() -> HTMLResponse:
    return HTMLResponse(PAGE)


@app.post("/tasks", status_code=201)
async def start_task(
    asked: Question, person_id: Person, background: BackgroundTasks, sec_fetch_site: Annotated[str, Header()] = ""
) -> str:
    # Another site, open in the same browser, starts no Task.
    if sec_fetch_site == "cross-site":
        raise HTTPException(403)
    # Once `ask()` returns, the Task goes on by itself: this request can end.
    task = await sdk.ask(asked.question, task_id=new_task_id(person_id), streaming=True)
    background.add_task(save_answer, task)
    return task.task_id


@app.get("/tasks/{task_id}")
async def follow_task(task_id: str, person_id: Person) -> Response:
    if not owns_task(person_id, task_id):
        raise HTTPException(404)
    if task_id in answers:
        return Response(saved_page(answers[task_id]), media_type="text/event-stream")
    page = sdk.open_task(task_id).to_sse()
    return StreamingResponse(page.body, page.status, page.headers)


if __name__ == "__main__":
    # A page that is still open holds the server until its Task ends, or for these seconds.
    uvicorn.run(app, host="localhost", port=8000, timeout_graceful_shutdown=5)
