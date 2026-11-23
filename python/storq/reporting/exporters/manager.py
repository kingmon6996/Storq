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

from pathlib import Path

from .json_exporter import JSONExporter
from .csv_exporter import CSVExporter
from .html_exporter import HTMLExporter
from .pdf_exporter import PDFExporter


class ExportManager:
    def __init__(self):
        self._exporters = {
            "json": JSONExporter(), "csv": CSVExporter(),
            "html": HTMLExporter(), "htm": HTMLExporter(),
            "pdf": PDFExporter(),
        }

    def export(self, report, path: Path, format: str):
        format = format.lower().lstrip(".")
        if format not in self._exporters:
            raise ValueError(f"unsupported report format: {format}")
        return self._exporters[format].export(report, path)
