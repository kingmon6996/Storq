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
class WorkflowConfig:
    max_concurrency: int = 4
    timeout: float | None = None
    deterministic: bool = False
    runtime: Any = None
    adapter: Any = None
    database_path: str | None = None

    def validate(self) -> None:
        if not isinstance(self.max_concurrency, int) or self.max_concurrency < 1:
            raise ValueError("max_concurrency must be a positive integer")
        if self.timeout is not None and self.timeout < 0:
            raise ValueError("timeout cannot be negative")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_concurrency": self.max_concurrency,
            "timeout": self.timeout,
            "deterministic": self.deterministic,
            "database_path": self.database_path,
        }
