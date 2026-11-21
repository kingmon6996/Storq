import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import storq

def main() -> None:
    with TemporaryDirectory() as directory:
        output = Path(directory)
        database = output / "report.sqlite"
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")

        inspection = storq.inspect_format(database)
        report = (
            storq.ReportBuilder(
                title="SQLite format inspection",
                report_type="database_inspection",
            )
            .add_inspection(inspection)
            .add_finding(
                storq.ReportFinding(
                    finding_id="header-check",
                    title="SQLite header checked",
                    severity="info",
                    description=f"Header valid: {inspection.header_valid}",
                )
            )
            .add_evidence(
                storq.ReportEvidence(
                    evidence_id="inspection-result",
                    source="example_6",
                    evidence_type="format-inspection",
                    reference=str(database),
                )
            )
            .build()
        )

        for file_format in ("json", "csv", "html"):
            result = report.export(output / f"report.{file_format}", file_format)
            print("Exported:", result.path, result.bytes_written)

        comparison = storq.compare_reports(report, report)
        print("Report comparison:", comparison)

        history = storq.report_history(output / "history")
        history.add(report)
        saved = history.get(report.metadata.report_id)
        print("Saved report:", saved["metadata"]["title"])


if __name__ == "__main__":
    main()
