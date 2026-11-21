from dataclasses import dataclass, field
import math
from typing import Any


@dataclass
class BenchmarkConfig:
    name: str = "Storq Benchmark"
    database: str | None = None
    profile: str = "mixed"
    seed: int = 1
    iterations: int = 1
    warmup: int = 0
    concurrency: int = 1
    timeout: float = 300
    operation_count: int = 1000
    read_ratio: float = 0.5
    resource_interval: float = 1.0
    workload: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        integer_fields = {
            "iterations": self.iterations,
            "warmup": self.warmup,
            "concurrency": self.concurrency,
            "operation_count": self.operation_count,
        }
        for field_name, value in integer_fields.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{field_name} must be an integer")
        if self.iterations < 1:
            raise ValueError("iterations must be at least 1")
        if self.warmup < 0:
            raise ValueError("warmup cannot be negative")
        if self.concurrency < 1:
            raise ValueError("concurrency must be positive")
        if self.operation_count < 1:
            raise ValueError("operation_count must be positive")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("timeout must be a finite positive number")
        if not math.isfinite(self.read_ratio) or not 0 <= self.read_ratio <= 1:
            raise ValueError("read_ratio must be between zero and one")
        if not math.isfinite(self.resource_interval) or self.resource_interval <= 0:
            raise ValueError("resource_interval must be a finite positive number")
