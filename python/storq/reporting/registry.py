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

from collections.abc import Callable


class ReportTemplateRegistry:
    def __init__(self):
        self._templates: dict[str, Callable] = {}

    def register(self, name: str, factory=None):
        if factory is not None:
            self._templates[name.lower()] = factory
            return factory

        def decorator(value):
            self._templates[name.lower()] = value
            return value
        return decorator

    def unregister(self, name: str) -> None:
        self._templates.pop(name.lower(), None)

    def get(self, name: str) -> Callable:
        key = name.lower()
        if key not in self._templates:
            raise KeyError(f"unknown report template: {name}")
        return self._templates[key]

    def names(self) -> list[str]:
        return sorted(self._templates)


registry = ReportTemplateRegistry()
