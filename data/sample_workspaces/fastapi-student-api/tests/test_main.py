from main import health, list_tasks


def test_health_endpoint() -> None:
    assert health()["status"] == "ok"


def test_list_tasks_returns_items() -> None:
    tasks = list_tasks()
    assert len(tasks) == 2
    assert tasks[0]["id"] == "1"
