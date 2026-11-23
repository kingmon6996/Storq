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

import threading


class CancellationManager:
    def __init__(self):
        self._cancelled = False
        self._event = threading.Event()
        self._uncancellable_steps: set[str] = set()

    def request(self) -> None:
        self._cancelled = True
        self._event.set()

    @property
    def requested(self) -> bool:
        return self._cancelled

    def mark_uncancellable(self, step_name: str) -> None:
        self._uncancellable_steps.add(step_name)

    @property
    def uncancellable_steps(self) -> set[str]:
        return set(self._uncancellable_steps)
