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


def test_prometheus_metrics_include_worker_and_render_queue_gauges():
    metrics = RequestMetrics()

    output = metrics.render_prometheus({
        "online_worker_count": 2,
        "jobs": {"queued": 3, "rendering": 1, "completed": 9},
    })

    assert "code_video_studio_workers_online 2" in output
    assert 'code_video_studio_render_jobs{status="queued"} 3' in output
    assert 'code_video_studio_render_jobs{status="failed"} 0' in output
