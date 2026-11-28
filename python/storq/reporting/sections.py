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

from .models import ReportFinding, ReportSection


def summarize_findings(findings: list[ReportFinding]) -> str:
    counts = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
    if not counts:
        return "No findings were established by the available source results."
    critical = counts.get("critical", 0)
    high = counts.get("high", 0)
    return (
        f"The available evidence established {len(findings)} finding(s), "
        f"including {critical} critical and {high} high-severity finding(s)."
    )


def append_summary(report) -> None:
    report.sections.insert(0, ReportSection(
        "executive_summary", "Executive Summary",
        {"summary": summarize_findings(report.findings)}))
