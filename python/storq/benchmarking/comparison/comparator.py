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

from .regression import detect_regressions, RegressionThresholds
from .comparison_result import BenchmarkComparison


def compare_benchmarks(baseline, current, thresholds=None) -> BenchmarkComparison:
    baseline_config = baseline.configuration
    current_config = current.configuration
    incompatible = []
    for key in ("profile", "concurrency"):
        if baseline_config.get(key) != current_config.get(key):
            incompatible.append(f"{key}: {baseline_config.get(key)!r} != {current_config.get(key)!r}")
    if baseline.environment.get("database_engine") != current.environment.get("database_engine"):
        incompatible.append("database engines differ")
    changes = detect_regressions(baseline, current, RegressionThresholds(thresholds or {}))
    return BenchmarkComparison(
        baseline_id=baseline.benchmark_id,
        current_id=current.benchmark_id,
        comparable=not incompatible,
        incompatibility_reasons=incompatible,
        regressions=changes,
    )
