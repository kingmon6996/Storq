# Copyright 2026 Team Classic Clove
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import csv
from pathlib import Path
from typing import Iterable

from .base import ReportExporter
from ..models import Report, ReportExportResult


class CSVExporter(ReportExporter):
    def export(self, report: Report, path: Path) -> ReportExportResult:
        self.validate_path(path)
        rows = []
        columns = {"section", "title", "property", "value"}
        for section in report.sections:
            for key, value in section.content.items():
                rows.append({"section": section.section_id, "title": section.title,
                             "property": key, "value": value})
        for section in report.sections:
            for table in section.tables:
                for table_row in table.rows:
                    columns.update(table_row.keys())
                    rows.append({"section": section.section_id, "title": table.title, **table_row})
        with path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=sorted(columns | set().union(*[row.keys() for row in rows]) if rows else columns))
            writer.writeheader()
            writer.writerows(rows)
        return ReportExportResult(str(path), "csv", path.stat().st_size)
