# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.5.0"]
# ///
"""Creates a Library, adds a document, and reads both back.

Needs DUALEAI_TOKEN, and `library:read` and `library:write` on `library:examples/library-management/*`.
"""

import asyncio
from uuid import uuid4

from dualeai import FileData, create_sdk

sdk = create_sdk()


async def main() -> None:
    library = await sdk.libraries.create(f"examples/library-management/{uuid4()}")
    library = await sdk.libraries.update(library.id, tags={"purpose": "example"})
    print(f"Library {library.id}: {library.path}")

    policy = FileData(
        data=b"Synthetic retention policy\nKeep example records for 30 days.\n",
        filename="synthetic-policy.txt",
        description="Synthetic retention policy",
    )
    await sdk.libraries.upload(library.id, [policy])

    cursor = None
    while True:
        page = await sdk.libraries.list_documents(library.id, cursor=cursor)
        for listed in page.documents:
            document = await sdk.libraries.wait_for_document(library.id, listed.document_id)
            print(f"{document.filename}: {document.failure.detail if document.failure else document.status}")
        cursor = page.next_cursor
        if cursor is None:
            break

    print("The Library stays until a person who can delete it does so in the Dashboard.")


asyncio.run(main())
