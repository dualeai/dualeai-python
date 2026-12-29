# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.5.0", "pydantic~=2.12"]
# ///
"""Continues a Task, and asks the second one for a typed result. Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID."""

import asyncio

from pydantic import BaseModel

from dualeai import create_sdk


class Chapter(BaseModel):
    title: str
    sentences: list[str]


sdk = create_sdk()


async def main() -> None:
    story = await sdk.ask("Write a three-sentence story about a friendly robot.")
    print(await story.result())

    following = await story.next("Add a princess, then give a title and exactly three sentences.", result=Chapter)
    chapter = await following.result()
    print(chapter.title, *chapter.sentences, sep="\n")


asyncio.run(main())
