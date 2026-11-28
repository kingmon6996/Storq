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

import asyncio
import inspect
import uuid
from datetime import datetime, timezone

from .config import TestConfig
from .models import SuiteResult, TestResult, TestStatus


class TestSuite:
    def __init__(self, name: str, config: TestConfig | None = None):
        self.id = str(uuid.uuid4())
        self.name = name
        self.config = config or TestConfig()
        self.config.validate()
        self.tests = []
        self.status = "created"

    def add(self, case, dependencies=None):
        if dependencies:
            case.dependencies = list(dependencies)
        self.tests.append(case)
        return self

    def _validate(self):
        names = [case.name for case in self.tests]
        if len(names) != len(set(names)):
            raise ValueError("test names must be unique")
        known = set(names)
        for case in self.tests:
            unknown = set(case.dependencies) - known
            if unknown:
                raise ValueError(f"{case.name} has unknown dependencies: {sorted(unknown)}")
        visiting, visited = set(), set()
        by_name = {case.name: case for case in self.tests}

        def visit(name):
            if name in visiting:
                raise ValueError(f"circular test dependency involving {name}")
            if name in visited:
                return
            visiting.add(name)
            for dependency in by_name[name].dependencies:
                visit(dependency)
            visiting.remove(name)
            visited.add(name)

        for name in names:
            visit(name)

    async def _run_case(self, case, context, capabilities):
        started = datetime.now(timezone.utc)
        result = TestResult(case.id, case.name, TestStatus.RUNNING, start_time=started)
        required = set(case.required_capabilities)
        if required and not required.issubset(set(capabilities)):
            result.status = TestStatus.UNSUPPORTED
            result.findings.append({
                "reason": "required capabilities unavailable",
                "required": sorted(required),
            })
            result.end_time = datetime.now(timezone.utc)
            return result
        start = asyncio.get_running_loop().time()
        try:
            setup = case.setup(context)
            if inspect.isawaitable(setup):
                setup = await asyncio.wait_for(setup, case.timeout or self.config.timeout)
            execute = case.execute(context)
            if inspect.isawaitable(execute):
                execute = await asyncio.wait_for(execute, case.timeout or self.config.timeout)
            raw = execute
            validate = case.validate(context, raw)
            if inspect.isawaitable(validate):
                validate = await asyncio.wait_for(validate, case.timeout or self.config.timeout)
            valid = validate
            result.status = TestStatus.PASSED if valid else TestStatus.FAILED
            if not valid:
                result.errors.append("test validation returned false")
        except asyncio.CancelledError:
            result.status = TestStatus.CANCELLED
            raise
        except Exception as error:
            result.status = TestStatus.FAILED
            result.errors.append(f"{type(error).__name__}: {error}")
        finally:
            try:
                teardown = case.teardown(context)
                if inspect.isawaitable(teardown):
                    await teardown
            except Exception as error:
                if result.status != TestStatus.CANCELLED:
                    result.status = TestStatus.FAILED
                result.errors.append(f"teardown {type(error).__name__}: {error}")
            result.end_time = datetime.now(timezone.utc)
            result.duration = asyncio.get_running_loop().time() - start
        return result

    async def run(self, context=None, capabilities=None):
        self._validate()
        self.status = "running"
        context = context or {}
        capabilities = set(capabilities or ())
        suite_started = datetime.now(timezone.utc)
        clock = asyncio.get_running_loop().time()
        results = {}
        pending = {case.name: case for case in self.tests}
        completed = set()
        failed = set()

        while pending:
            ready = [
                case for name, case in pending.items()
                if name not in completed
                and all(dep in completed for dep in case.dependencies)
                and not any(dep in failed for dep in case.dependencies)
            ]
            skipped = [
                case for case in list(pending.values())
                if any(dep in failed for dep in case.dependencies)
            ]
            for case in skipped:
                result = TestResult(case.id, case.name, TestStatus.SKIPPED)
                result.findings.append({"reason": "required dependency failed"})
                results[case.name] = result
                pending.pop(case.name, None)
                completed.add(case.name)
            if self.config.fail_fast and failed:
                break
            if not ready:
                if pending:
                    raise RuntimeError("test dependency scheduling could not make progress")
                break
            semaphore = asyncio.Semaphore(self.config.max_workers)

            async def guarded(case):
                async with semaphore:
                    return await self._run_case(case, context, capabilities)

            batch = ready[:self.config.max_workers]
            outputs = await asyncio.wait_for(
                asyncio.gather(*(guarded(case) for case in batch)),
                timeout=self.config.suite_timeout or self.config.timeout,
            )
            for case, output in zip(batch, outputs):
                results[case.name] = output
                pending.pop(case.name, None)
                completed.add(case.name)
                if output.status == TestStatus.FAILED:
                    failed.add(case.name)
        if any(result.status == TestStatus.FAILED for result in results.values()):
            self.status = "partially_completed" if any(r.status == TestStatus.PASSED for r in results.values()) else "failed"
        elif pending and not results:
            self.status = "failed"
        else:
            self.status = "completed"
        end = datetime.now(timezone.utc)
        suite_result = SuiteResult(self.id, self.name, self.status, suite_started, end,
                                   asyncio.get_running_loop().time() - clock, results,
                                   [name for name, result in results.items() if result.status == TestStatus.FAILED])
        return suite_result
