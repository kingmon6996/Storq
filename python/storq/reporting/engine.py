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

from .builder import ReportBuilder
from .registry import registry
from .templates import TEMPLATES


class ReportingEngine:
    def create_report(self, source=None, template: str = "comprehensive", title: str | None = None):
        if title is None:
            title = template.replace("_", " ").title()
        report_type = template if template in TEMPLATES else "comprehensive"
        builder = ReportBuilder(title, report_type=report_type)
        if source is not None:
            source_type = type(source).__name__
            module = "workflow" if source_type == "WorkflowResult" else "module_result"
            builder.add(source, module)
        report = builder.build()
        return report

    create_report_from_workflow = create_report
