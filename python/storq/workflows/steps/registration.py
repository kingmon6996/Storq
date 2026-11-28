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

from .registry import registry
from .native import (
    FormatInspectionStep, DatabaseInspectionStep, PageAnalysisStep, WALAnalysisStep,
    SnapshotCreationStep, FaultInjectionStep, CrashSimulationStep,
    RecoveryVerificationStep, ForensicInvestigationStep, WorkloadExecutionStep,
    WorkloadReplayStep,
)

for step_type in (
    FormatInspectionStep, DatabaseInspectionStep, PageAnalysisStep, WALAnalysisStep,
    SnapshotCreationStep, FaultInjectionStep, CrashSimulationStep,
    RecoveryVerificationStep, ForensicInvestigationStep, WorkloadExecutionStep,
    WorkloadReplayStep,
):
    registry.register(step_type.__name__.lower(), step_type)
