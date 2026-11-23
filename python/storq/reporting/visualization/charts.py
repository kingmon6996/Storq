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

def page_distribution(report):
    counts = {}
    for section in report.sections:
        for key, value in section.content.items():
            if key in {"leaf_table_pages", "interior_table_pages", "leaf_index_pages",
                       "interior_index_pages", "overflow_pages", "unclassified_pages"}:
                if isinstance(value, (int, float)):
                    counts[key] = value
    if not counts:
        return {}, []
    return counts, list(counts)
