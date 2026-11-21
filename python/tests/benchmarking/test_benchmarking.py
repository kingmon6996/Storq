import asyncio
import threading

import storq
from storq.benchmarking.statistics import latency_stats, percentile, coefficient_of_variation


def test_controlled_percentiles():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert latency_stats([])["count"] == 0
    assert coefficient_of_variation([10, 10]) == 0


def test_benchmark_measurement():
    benchmark = storq.Benchmark("controlled", profile="read")
    result = asyncio.run(benchmark.run(iterations=2, warmup=1, operation=lambda: None,
                                       operation_count=3))
    assert result.status == "completed"
    assert len(result.measurements) == 2
    assert result.aggregate["latency_ns"]["count"] == 6


def test_benchmark_honors_concurrency_and_operation_count():
    async def verify():
        active = 0
        maximum_active = 0

        async def operation():
            nonlocal active, maximum_active
            active += 1
            maximum_active = max(maximum_active, active)
            await asyncio.sleep(0.005)
            active -= 1

        result = await storq.BenchmarkEngine().run(
            storq.BenchmarkConfig(iterations=1, operation_count=8, concurrency=3),
            operation=operation,
        )
        measurement = result.measurements[0]
        assert maximum_active == 3
        assert measurement.operation_count == 8
        assert measurement.successful_operations == 8
        assert measurement.failed_operations == 0

    asyncio.run(verify())


def test_synchronous_benchmark_callbacks_run_concurrently():
    barrier = threading.Barrier(2)

    def operation():
        barrier.wait(timeout=1)

    result = asyncio.run(storq.BenchmarkEngine().run(
        storq.BenchmarkConfig(iterations=1, operation_count=4, concurrency=2),
        operation=operation,
    ))
    measurement = result.measurements[0]
    assert measurement.successful_operations == 4
    assert measurement.failed_operations == 0


def test_benchmark_reports_each_failed_operation():
    def operation():
        raise RuntimeError("controlled failure")

    result = asyncio.run(storq.BenchmarkEngine().run(
        storq.BenchmarkConfig(iterations=1, operation_count=4, concurrency=2),
        operation=operation,
    ))
    measurement = result.measurements[0]
    assert result.status == "failed"
    assert measurement.operation_count == 4
    assert measurement.successful_operations == 0
    assert measurement.failed_operations == 4
    assert len(result.errors) == 4


def test_benchmark_config_rejects_invalid_execution_limits():
    for config in (
        storq.BenchmarkConfig(operation_count=1.5),
        storq.BenchmarkConfig(concurrency=0),
        storq.BenchmarkConfig(timeout=float("nan")),
        storq.BenchmarkConfig(read_ratio=float("nan")),
    ):
        try:
            config.validate()
        except ValueError:
            pass
        else:
            raise AssertionError("invalid benchmark config was accepted")


def test_regression_detection():
    baseline = storq.Benchmark("baseline", profile="mixed")
    current = storq.Benchmark("current", profile="mixed")
    async def run(item):
        return await item.run(iterations=1, operation=lambda: None, operation_count=1)
    before = asyncio.run(run(baseline))
    after = asyncio.run(run(current))
    comparison = storq.compare_benchmarks(before, after, {"throughput": -0.05})
    assert comparison.comparable
