"""Tests for routes/flow_history.py — flow run-history persistence.

Covers GET / POST / DELETE on /api/flow-runs, the 200-record cap, oversized
record rejection, id/ts defaulting, and the corrupt-store fallback.
"""

from __future__ import annotations

import json
import os
import tempfile

import flask

from routes.flow_history import flow_history_bp, _read_runs, _write_runs, _store_path


def _build_app(root_path: str):
    app = flask.Flask(__name__, root_path=root_path)
    app.register_blueprint(flow_history_bp)
    return app


class TestFlowHistoryRoutes:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.app = _build_app(self.tmp)
        self.client = self.app.test_client()

    def test_get_runs_empty(self):
        r = self.client.get("/api/flow-runs")
        assert r.status_code == 200
        assert r.get_json() == {"runs": []}

    def test_post_run_persists_and_reads_back(self):
        r = self.client.post("/api/flow-runs", json={"record": {"status": "pass"}})
        assert r.status_code == 200
        body = r.get_json()
        assert body["ok"] is True
        assert body["count"] == 1
        assert body["id"]

        r2 = self.client.get("/api/flow-runs")
        runs = r2.get_json()["runs"]
        assert len(runs) == 1
        assert runs[0]["status"] == "pass"

    def test_post_run_defaults_id_and_ts(self):
        r = self.client.post("/api/flow-runs", json={"record": {"status": "pass"}})
        record = self.client.get("/api/flow-runs").get_json()["runs"][0]
        assert isinstance(record["ts"], int)
        assert record["id"] == r.get_json()["id"]
        assert record["id"].startswith("r")

    def test_post_run_preserves_supplied_id_and_ts(self):
        self.client.post("/api/flow-runs", json={"record": {"id": "custom", "ts": 42}})
        record = self.client.get("/api/flow-runs").get_json()["runs"][0]
        assert record["id"] == "custom"
        assert record["ts"] == 42

    def test_post_rejects_missing_record(self):
        r = self.client.post("/api/flow-runs", json={})
        assert r.status_code == 400
        assert r.get_json()["code"] == "VALIDATION"

    def test_post_rejects_non_dict_record(self):
        r = self.client.post("/api/flow-runs", json={"record": ["not", "a", "dict"]})
        assert r.status_code == 400
        assert r.get_json()["code"] == "VALIDATION"

    def test_post_rejects_oversized_record(self):
        big = {"blob": "x" * 70_000}
        r = self.client.post("/api/flow-runs", json={"record": big})
        assert r.status_code == 400
        assert r.get_json()["code"] == "PAYLOAD_TOO_LARGE"

    def test_post_caps_at_200_records(self):
        for i in range(210):
            self.client.post("/api/flow-runs", json={"record": {"id": f"r{i}", "n": i}})
        runs = self.client.get("/api/flow-runs").get_json()["runs"]
        assert len(runs) == 200
        # Oldest records are trimmed; the newest survives.
        assert runs[-1]["n"] == 209
        assert runs[0]["n"] == 10

    def test_delete_clears_runs(self):
        self.client.post("/api/flow-runs", json={"record": {"id": "x"}})
        r = self.client.delete("/api/flow-runs")
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        assert self.client.get("/api/flow-runs").get_json()["runs"] == []


class TestFlowHistoryHelpers:
    def setup_method(self):
        self.tmp = tempfile.mkdtemp()
        self.app = _build_app(self.tmp)

    def test_read_runs_missing_file_returns_empty(self):
        with self.app.app_context():
            assert _read_runs() == []

    def test_read_runs_corrupt_json_returns_empty(self):
        with self.app.app_context():
            path = _store_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not valid json")
            assert _read_runs() == []

    def test_read_runs_non_dict_payload_returns_empty(self):
        with self.app.app_context():
            path = _store_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump([1, 2, 3], f)
            assert _read_runs() == []

    def test_read_runs_runs_not_list_returns_empty(self):
        with self.app.app_context():
            path = _store_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"runs": "nope"}, f)
            assert _read_runs() == []

    def test_write_then_read_roundtrip(self):
        with self.app.app_context():
            _write_runs([{"id": "a"}, {"id": "b"}])
            assert [r["id"] for r in _read_runs()] == ["a", "b"]

    def test_write_creates_data_dir(self):
        with self.app.app_context():
            _write_runs([{"id": "a"}])
            assert os.path.isfile(_store_path())
