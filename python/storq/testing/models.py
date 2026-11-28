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
from datetime import datetime
from enum import Enum
from typing import Any
import uuid


class TestStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    UNSUPPORTED = "unsupported"
    CANCELLED = "cancelled"


@dataclass
class TestResult:
    test_id: str
    test_name: str
    status: TestStatus = TestStatus.PENDING
    start_time: datetime | None = None
    end_time: datetime | None = None
    duration: float = 0.0
    assertions: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Any] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)

    @property
    def successful(self) -> bool:
        return self.status == TestStatus.PASSED


@dataclass
class SuiteResult:
    suite_id: str
    suite_name: str
    status: str = "created"
    start_time: datetime | None = None
    end_time: datetime | None = None
    duration: float = 0.0
    results: dict[str, TestResult] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(r.status == TestStatus.PASSED for r in self.results.values())

    @property
    def failed(self) -> int:
        return sum(r.status == TestStatus.FAILED for r in self.results.values())

    @property
    def skipped(self) -> int:
        return sum(r.status in {TestStatus.SKIPPED, TestStatus.UNSUPPORTED} for r in self.results.values())

    @property
    def cancelled(self) -> int:
        return sum(r.status == TestStatus.CANCELLED for r in self.results.values())
