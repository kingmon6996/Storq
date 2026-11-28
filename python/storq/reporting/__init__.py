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

from .models import (
    Report, ReportMetadata, ReportSection, ReportFinding, ReportStatistics,
    ReportEvidence, ReportChart, ReportTimeline, ReportTable, ReportExportResult,
)
from .config import ReportingConfig
from .builder import ReportBuilder
from .engine import ReportingEngine
from .normalizer import ReportDataNormalizer
from .registry import ReportTemplateRegistry, registry
from .comparison.comparison_result import ReportComparison
from .comparison.report_comparator import compare_reports
from .history.history_manager import ReportHistory, report_history
from .visualization.engine import VisualizationEngine, OptionalDependencyError

__all__ = [
    "Report", "ReportMetadata", "ReportSection", "ReportFinding",
    "ReportStatistics", "ReportEvidence", "ReportChart", "ReportTimeline",
    "ReportTable", "ReportExportResult", "ReportingConfig", "ReportBuilder",
    "ReportingEngine", "ReportDataNormalizer", "ReportTemplateRegistry", "registry",
    "ReportComparison", "compare_reports", "ReportHistory", "report_history",
    "VisualizationEngine", "OptionalDependencyError",
]
