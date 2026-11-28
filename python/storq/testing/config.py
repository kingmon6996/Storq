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
class RetryConfig:
    max_attempts: int = 1
    delay: float = 0.0

    def validate(self) -> None:
        if self.max_attempts < 1 or self.delay < 0:
            raise ValueError("retry attempts and delay must be valid non-negative values")


@dataclass
class TestConfig:
    seed: int = 1
    timeout: float = 300
    suite_timeout: float | None = None
    max_workers: int = 1
    fail_fast: bool = False
    test_isolation: bool = True
    retry: RetryConfig = field(default_factory=RetryConfig)
    preserve_artifacts: bool = False
    resource_limits: dict[str, int] = field(default_factory=dict)
    database_adapter: str | None = None
    logging: dict[str, Any] = field(default_factory=dict)
    environment: dict[str, Any] = field(default_factory=dict)
    cleanup_policy: str = "always"

    def validate(self) -> None:
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.suite_timeout is not None and self.suite_timeout <= 0:
            raise ValueError("suite_timeout must be positive")
        if self.max_workers < 1:
            raise ValueError("max_workers must be positive")
        if isinstance(self.retry, dict):
            self.retry = RetryConfig(**self.retry)
        self.retry.validate()
        for name, limit in self.resource_limits.items():
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit < 0:
                raise ValueError(f"resource limit {name!r} must be non-negative")
        if self.cleanup_policy not in {"always", "success", "never", "preserve-on-failure"}:
            raise ValueError("unsupported cleanup policy")
