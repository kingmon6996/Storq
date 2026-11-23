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
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from .config import BenchmarkConfig
from .environment import environment_fingerprint
from .models import BenchmarkMeasurement, BenchmarkResult
from .statistics import latency_stats, mean, coefficient_of_variation


class Benchmark:
    def __init__(self, name: str, database: str | None = None, profile: str = "mixed", seed: int = 1):
        self.name = name
        self.database = database
        self.profile = profile
        self.seed = seed

    async def run(self, iterations=1, warmup=0, operation=None, **kwargs):
        config = BenchmarkConfig(
            name=self.name, database=self.database, profile=self.profile,
            seed=self.seed, iterations=iterations, warmup=warmup, **kwargs)
        return await BenchmarkEngine().run(config, operation=operation)


class BenchmarkEngine:
    async def run(
        self,
        config: BenchmarkConfig | dict,
        operation: Callable[[], Awaitable | object] | None = None,
    ) -> BenchmarkResult:
        if isinstance(config, dict):
            config = BenchmarkConfig(**config)
        config.validate()
        if operation is None:
            raise ValueError("a benchmark operation callable is required; workloads must execute real operations")
        if not callable(operation):
            raise TypeError("benchmark operation must be callable")
        started = datetime.now(timezone.utc)
        result = BenchmarkResult(
            name=config.name, profile=config.profile, database=config.database, seed=config.seed,
            start_time=started, warmup_iterations=config.warmup,
            measurement_iterations=config.iterations,
            environment=environment_fingerprint("sqlite" if config.database else None, config.workload),
            configuration={
                "iterations": config.iterations, "warmup": config.warmup,
                "concurrency": config.concurrency, "operation_count": config.operation_count,
                "read_ratio": config.read_ratio, "profile": config.profile,
            },
        )

        async def execute_once(measurement: BenchmarkMeasurement):
            is_async = inspect.iscoroutinefunction(operation) or inspect.iscoroutinefunction(
                getattr(operation, "__call__", None)
            )
            if is_async:
                returned = operation()
            else:
                returned = await asyncio.to_thread(operation)
            if asyncio.iscoroutine(returned) or isinstance(returned, Awaitable):
                await returned

        for _ in range(config.warmup):
            try:
                await asyncio.wait_for(execute_once(BenchmarkMeasurement()), config.timeout)
            except Exception as error:
                result.errors.append(f"warmup {type(error).__name__}: {error}")

        for _ in range(config.iterations):
            measurement = BenchmarkMeasurement()
            monotonic_start = time.perf_counter_ns()
            errors = []

            async def worker(operation_count: int) -> None:
                for _ in range(operation_count):
                    before = time.perf_counter_ns()
                    try:
                        await asyncio.wait_for(execute_once(measurement), config.timeout)
                        measurement.successful_operations += 1
                    except Exception as error:
                        message = f"{type(error).__name__}: {error}"
                        errors.append(message)
                    finally:
                        measurement.operation_latencies_ns.append(time.perf_counter_ns() - before)

            worker_count = min(config.concurrency, config.operation_count)
            operations_per_worker, extra_operations = divmod(config.operation_count, worker_count)
            workers = [
                worker(operations_per_worker + (index < extra_operations))
                for index in range(worker_count)
            ]
            await asyncio.gather(*workers)

            elapsed = (time.perf_counter_ns() - monotonic_start) / 1e9
            measurement.elapsed_seconds = elapsed
            measurement.operation_count = len(measurement.operation_latencies_ns)
            measurement.failed_operations = len(errors)
            if errors:
                measurement.error = errors[0]
                result.errors.extend(errors)
            result.measurements.append(measurement)

        elapsed_values = [item.elapsed_seconds for item in result.measurements]
        operation_values = [item.successful_operations for item in result.measurements]
        latencies = [
            latency for measurement in result.measurements
            for latency in measurement.operation_latencies_ns
        ]
        result.aggregate = {
            "latency_ns": latency_stats(latencies),
            "elapsed_seconds": latency_stats(elapsed_values),
            "operations_per_second": [
                count / elapsed if elapsed > 0 else None
                for count, elapsed in zip(operation_values, elapsed_values)
            ],
            "coefficient_of_variation": coefficient_of_variation(elapsed_values),
        }
        result.aggregate["throughput_mean"] = mean(result.aggregate["operations_per_second"])
        result.status = "failed" if result.errors else "completed"
        result.end_time = datetime.now(timezone.utc)
        return result
