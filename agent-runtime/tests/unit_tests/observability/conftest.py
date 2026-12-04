import pytest


@pytest.fixture(autouse=True)
def _reset_otel_tracer_singleton():
    """每个用例前后复位进程级 OTel tracer 单例，避免跨用例污染（#1708 单例）。"""
    from agent_runtime.observability import tracer_otel as tracer_otel_mod

    prev = getattr(tracer_otel_mod, "_otel_tracer", None)
    setattr(tracer_otel_mod, "_otel_tracer", None)
    try:
        yield
    finally:
        setattr(tracer_otel_mod, "_otel_tracer", prev)