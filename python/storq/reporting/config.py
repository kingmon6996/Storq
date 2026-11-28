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

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ReportingConfig:
    theme: str = "light"
    include_evidence: bool = True
    include_raw_data: bool = False
    interactive_charts: bool = False
    width: int = 1000
    height: int = 600
    dpi: int = 150
    page_size: str = "A4"
    max_displayed_records: int = 10000
    chart_backend: str = "matplotlib"
    html_self_contained: bool = True
    chart_settings: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.theme not in {"light", "dark"}:
            raise ValueError("theme must be light or dark")
        if self.width <= 0 or self.height <= 0 or self.dpi <= 0:
            raise ValueError("chart dimensions and DPI must be positive")
        if self.max_displayed_records < 0:
            raise ValueError("maximum displayed records cannot be negative")
