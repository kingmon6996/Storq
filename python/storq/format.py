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

"""Python interface for Storq native format operations."""

try:
    from . import _native
except ImportError:
    _native = None


def supported_page_sizes():
    return _native.supported_storq_page_sizes() if _native else [4096, 8192, 16384, 32768, 65536]


def create(path, page_size=4096):
    if _native is None or getattr(_native, "create_storq_database", None) is None:
        raise RuntimeError("The Storq native extension is not available")
    return _native.create_storq_database(str(path), page_size)


def inspect(path, read_only=True):
    del read_only
    if _native is None or getattr(_native, "inspect_storq_database", None) is None:
        raise RuntimeError("The Storq native extension is not available")
    return _native.inspect_storq_database(str(path))
