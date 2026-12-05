"""OpenTelemetry setup.

HTTP metrics are recorded automatically and served in the Prometheus format
on `/metrics`. Record custom metrics from anywhere in the app with a meter:

    from app import telemetry

    _todos_created = telemetry.get_meter(__name__).create_counter(
        "todos_created", description="Number of to-dos created."
    )
    _todos_created.add(1)
"""

import fastapi
from opentelemetry import metrics
from opentelemetry.exporter import prometheus as otel_prometheus
from opentelemetry.instrumentation import fastapi as otel_fastapi
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk import resources
import prometheus_client

get_meter = metrics.get_meter


def setup(app: fastapi.FastAPI, service_name: str) -> None:
    """Instruments the app and exposes its metrics on `/metrics`.

    Args:
        app: The application to instrument.
        service_name: Name the metrics are reported under.
    """
    metrics.set_meter_provider(
        sdk_metrics.MeterProvider(
            resource=resources.Resource.create(
                {resources.SERVICE_NAME: service_name}
            ),
            metric_readers=[otel_prometheus.PrometheusMetricReader()],
        )
    )
    otel_fastapi.FastAPIInstrumentor.instrument_app(
        app, excluded_urls="/metrics,/healthz"
    )

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint() -> fastapi.Response:
        return fastapi.Response(
            prometheus_client.generate_latest(),
            media_type=prometheus_client.CONTENT_TYPE_LATEST,
        )
