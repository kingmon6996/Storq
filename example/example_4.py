import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq


async def run_example(directory: Path) -> None:
    database = directory / "workflow.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

    workflow = (
        storq.WorkflowBuilder("inspect sample database")
        .inspect_format(str(database), name="format")
        .build()
    )
    result = await workflow.execute()
    print("Workflow status:", result.status)
    print("Header valid:", result.output("format").header_valid)

    history = storq.workflows.WorkflowHistory(directory / "workflow-history.jsonl")
    history.record(result, template="format-inspection")
    print("History entries:", len(history.by_id(result.workflow_id)))

    definition = storq.workflows.serialize_json(workflow)
    restored = storq.workflows.deserialize(definition)
    print("Serialized workflow:", restored.name, restored.to_dict()["steps"])


def main() -> None:
    with TemporaryDirectory() as directory:
        asyncio.run(run_example(Path(directory)))


if __name__ == "__main__":
    main()
