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

from abc import ABC, abstractmethod
import uuid
from typing import Any


class TestCase(ABC):
    category = "reliability"
    tags: tuple[str, ...] = ()
    required_capabilities: tuple[str, ...] = ()
    timeout: float | None = None

    def __init__(self, name: str | None = None, description: str = "", dependencies=None, config=None):
        self._name = name
        self.description = description
        self.dependencies = list(dependencies or [])
        self.config = dict(config or {})
        self.id = str(uuid.uuid4())

    @property
    def name(self) -> str:
        if self._name is None:
            return self.__class__.__name__
        return self._name

    async def setup(self, context) -> None:
        return None

    @abstractmethod
    async def execute(self, context) -> Any:
        raise NotImplementedError

    async def validate(self, context, result) -> bool:
        return True

    async def teardown(self, context) -> None:
        return None


class UnsupportedCapabilityTest(TestCase):
    async def execute(self, context):
        return None

    async def validate(self, context, result):
        return True
