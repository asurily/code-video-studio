from app.observability import RequestMetrics


def test_prometheus_metrics_include_route_status_and_duration():
    metrics = RequestMetrics()
    metrics.begin()
    metrics.finish("POST", "/api/projects/{project_id}/render/start", 202, 0.125)

    output = metrics.render_prometheus()

    assert 'method="POST",route="/api/projects/{project_id}/render/start",status="202"' in output
    assert "code_video_studio_http_requests_total" in output
    assert " 1" in output
    assert "0.125000" in output
