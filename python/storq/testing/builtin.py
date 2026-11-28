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

from .cases import TestCase


class FormatHeaderTest(TestCase):
    category = "page_integrity"
    tags = ("format", "header")
    async def execute(self, context):
        path = context.get("database")
        if path is None:
            return False
        import storq
        result = storq.inspect_format(path) if callable(storq.inspect_format) else None
        return result
    async def validate(self, context, result):
        return result is not None and bool(getattr(result, "header_valid", False))


class CapabilityPlaceholderTest(TestCase):
    def __init__(self, name, category, required=None):
        super().__init__(name=name)
        self.category = category
        self.required_capabilities = tuple(required or ())
    async def execute(self, context):
        return True


def page_integrity():
    return FormatHeaderTest("format_header")


def wal_integrity():
    return CapabilityPlaceholderTest("wal_integrity", "wal_integrity",
                                      ("wal_inspection",))


def recovery_consistency():
    return CapabilityPlaceholderTest("recovery_consistency", "crash_recovery",
                                      ("crash_recovery",))


def storage_reliability():
    return CapabilityPlaceholderTest("storage_reliability", "storage",
                                      ("storage_operations",))


def fault_tolerance():
    return CapabilityPlaceholderTest("fault_tolerance", "fault_tolerance",
                                      ("fault_injection",))


def transaction_consistency():
    return CapabilityPlaceholderTest("transaction_consistency", "transaction_consistency",
                                      ("transactions",))


def concurrency_reliability():
    return CapabilityPlaceholderTest("concurrency_reliability", "concurrency",
                                      ("concurrency",))


BUILTIN_SUITES = {
    "storage": ("storage_reliability",),
    "page_integrity": ("format_header",),
    "wal_integrity": ("wal_integrity",),
    "fault_tolerance": ("fault_tolerance",),
    "crash_recovery": ("crash_recovery",),
    "transaction_consistency": ("transaction_consistency",),
    "concurrency": ("concurrency_reliability",),
}
