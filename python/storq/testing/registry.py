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

class TestCaseRegistry:
    def __init__(self):
        self._cases = {}

    def register(self, case=None, name=None):
        if name is not None and case is not None:
            self._cases[name] = case
            return case
        if name is not None:
            def decorator(cls):
                self._cases[name] = cls
                return cls
            return decorator
        self._cases[case.__class__.name if hasattr(case.__class__, "name") else case.name] = case
        return case

    def unregister(self, name: str) -> None:
        self._cases.pop(name, None)

    def get(self, name: str):
        return self._cases[name]

    def filter(self, category=None, tags=None, capabilities=None):
        selected = []
        tags = set(tags or ())
        capabilities = set(capabilities or ())
        for case in self._cases.values():
            if category and getattr(case, "category", "") != category:
                continue
            if tags and not tags.intersection(getattr(case, "tags", ())):
                continue
            required = set(getattr(case, "required_capabilities", ()))
            if capabilities and not required.issubset(capabilities):
                continue
            selected.append(case)
        return selected


registry = TestCaseRegistry()
