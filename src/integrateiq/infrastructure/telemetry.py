"""Explicit instrumentation only. Never export URLs, exceptions, headers or bodies."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter
from uuid import UUID

from opentelemetry import trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    ConsoleMetricExporter,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from integrateiq.core.config import Settings

propagation = TraceContextTextMapPropagator()
tracer: trace.Tracer | None = None
metrics: MeterProvider | None = None


def configure(settings: Settings, component: str) -> None:
    global tracer, metrics
    if settings.telemetry_backend == "disabled" or tracer is not None:
        return
    resource = Resource.create({"service.name": f"integrateiq-{component}"})
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_ratio)),
    )
    if settings.telemetry_backend == "azure":
        from azure.monitor.opentelemetry.exporter import (
            AzureMonitorMetricExporter,
            AzureMonitorTraceExporter,
        )

        assert settings.applicationinsights_connection_string
        connection = settings.applicationinsights_connection_string.get_secret_value()
        spans = AzureMonitorTraceExporter(
            connection_string=connection, disable_offline_storage=True
        )
        data = AzureMonitorMetricExporter(
            connection_string=connection, disable_offline_storage=True
        )
    else:
        spans = ConsoleSpanExporter()
        data = ConsoleMetricExporter()
    provider.add_span_processor(BatchSpanProcessor(spans))
    tracer = provider.get_tracer("integrateiq")
    metrics = MeterProvider(
        resource=resource, metric_readers=[PeriodicExportingMetricReader(data)]
    )


def parent() -> str | None:
    if not tracer:
        return None
    carrier: dict[str, str] = {}
    propagation.inject(carrier)
    return carrier.get("traceparent")


def count(name: str, amount: int = 1, outcome: str = "ok") -> None:
    if metrics:
        metrics.get_meter("integrateiq").create_counter(name).add(
            amount, {"outcome": outcome}
        )


@contextmanager
def span(
    name: str, *, upstream: str | None = None, execution: UUID | None = None
) -> Iterator[trace.Span]:
    if not tracer:
        yield trace.INVALID_SPAN
        return
    context = propagation.extract({"traceparent": upstream}) if upstream else None
    started = perf_counter()
    status = "ok"
    with tracer.start_as_current_span(
        name, context=context, record_exception=False, set_status_on_exception=False
    ) as current:
        if execution:
            current.set_attribute("execution.id", str(execution))
        try:
            yield current
        except BaseException:
            current.set_status(trace.StatusCode.ERROR)
            status = "error"
            raise
        finally:
            if metrics:
                metrics.get_meter("integrateiq").create_histogram(
                    "operation.duration", unit="s"
                ).record(
                    perf_counter() - started, {"operation": name, "outcome": status}
                )
