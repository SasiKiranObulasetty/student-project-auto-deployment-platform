from fastapi import FastAPI

app = FastAPI(title="Student Study Planner API", version="1.0.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "study-planner"}


@app.get("/tasks")
def list_tasks() -> list[dict[str, str]]:
    return [
        {"id": "1", "title": "Finish operating systems lab", "status": "pending"},
        {"id": "2", "title": "Push container config", "status": "done"},
    ]
