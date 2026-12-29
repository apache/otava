# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

from datetime import datetime
from types import SimpleNamespace
from typing import List, Optional

from otava.config import load_config_from_file
from otava.grafana import Annotation
from otava.main import Otava, script_main
from otava.series import AnalyzedSeries, Metric, Series
from otava.test_config import GraphiteMetric, GraphiteTestConfig


class FakeGrafana:
    """In-memory Grafana stub matching /api/annotations exact tag filtering."""

    def __init__(self):
        self.url = "http://grafana.test/"
        self.annotations: List[Annotation] = []
        self.fetch_calls: List[Optional[List[str]]] = []
        self._next_id = 1

    def fetch_annotations(
        self, start: Optional[datetime], end: Optional[datetime], tags: List[str] = None
    ) -> List[Annotation]:
        self.fetch_calls.append(list(tags) if tags is not None else None)
        if not tags:
            return list(self.annotations)
        required = set(tags)
        return [a for a in self.annotations if required.issubset(a.tags)]

    def create_annotations(self, *annotations: Annotation):
        for annotation in annotations:
            self.annotations.append(
                Annotation(
                    id=self._next_id,
                    time=annotation.time,
                    text=annotation.text,
                    tags=list(annotation.tags),
                )
            )
            self._next_id += 1

    def delete_annotations(self, *ids: int):
        ids_to_delete = set(ids)
        self.annotations = [a for a in self.annotations if a.id not in ids_to_delete]


def _graphite_test(name: str) -> GraphiteTestConfig:
    return GraphiteTestConfig(
        name=name,
        prefix=f"perf.%{{BRANCH}}.{name}",
        metrics=[GraphiteMetric("throughput", 1, 1.0, "throughput", annotate=[])],
        tags=[],
        annotate=[],
    )


def _analyzed_series(test_name: str) -> AnalyzedSeries:
    values = [100.0] * 6 + [200.0] * 6
    series = Series(
        test_name,
        branch="main",
        time=[1704067200 + i * 86400 for i in range(len(values))],
        metrics={"throughput": Metric(1, 1.0)},
        data={"throughput": values},
        attributes={"commit": [f"c{i}" for i in range(len(values))]},
    )
    return series.analyze()


def test_remove_grafana_annotations_matches_tags_created_by_update():
    conf = load_config_from_file("tests/resources/sample_config.yaml")
    otava = Otava(conf)
    fake_grafana = FakeGrafana()
    setattr(otava, "_Otava__grafana", fake_grafana)

    test_a = _graphite_test("test_a")
    test_b = _graphite_test("test_b")
    otava.update_grafana_annotations(test_a, _analyzed_series("test_a"))
    otava.update_grafana_annotations(test_b, _analyzed_series("test_b"))
    assert len(fake_grafana.annotations) == 2

    otava.remove_grafana_annotations(test_a, force=True)

    assert len(fake_grafana.annotations) == 1
    assert "test:test_b" in fake_grafana.annotations[0].tags
    assert fake_grafana.fetch_calls[-1] == ["otava", "change-point", "test:test_a"]


def test_remove_grafana_annotations_without_test_deletes_all():
    conf = load_config_from_file("tests/resources/sample_config.yaml")
    otava = Otava(conf)
    fake_grafana = FakeGrafana()
    setattr(otava, "_Otava__grafana", fake_grafana)

    otava.update_grafana_annotations(_graphite_test("test_a"), _analyzed_series("test_a"))
    otava.update_grafana_annotations(_graphite_test("test_b"), _analyzed_series("test_b"))
    assert len(fake_grafana.annotations) == 2

    otava.remove_grafana_annotations(None, force=True)

    assert fake_grafana.annotations == []
    assert set(fake_grafana.fetch_calls[-1]) == {"otava", "change-point"}


def test_remove_annotations_cli_deletes_only_requested_test(tmp_path, monkeypatch):
    config_file = tmp_path / "otava.yaml"
    config_file.write_text(
        "grafana:\n"
        "  url: http://grafana.test/\n"
        "  user: admin\n"
        "  password: secret\n"
        "tests:\n"
        "  remote1:\n"
        "    type: graphite\n"
        "    prefix: perf.remote1\n"
        "    metrics:\n"
        "      throughput:\n"
        "        suffix: throughput\n"
        "  remote2:\n"
        "    type: graphite\n"
        "    prefix: perf.remote2\n"
        "    metrics:\n"
        "      throughput:\n"
        "        suffix: throughput\n",
        encoding="utf-8",
    )

    stored = [
        {
            "id": 10,
            "time": 1704585600000,
            "text": "cp1",
            "tags": ["otava", "change-point", "test:remote1"],
        },
        {
            "id": 20,
            "time": 1704585600000,
            "text": "cp2",
            "tags": ["otava", "change-point", "test:remote2"],
        },
    ]
    get_params = []
    deleted_urls = []

    class _Response:
        def __init__(self, payload=None):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    def fake_get(url, params=None, auth=None):
        get_params.append(params)
        required = set((params or {}).get("tags", []))
        return _Response([a for a in stored if required.issubset(a["tags"])])

    def fake_delete(url, auth=None):
        deleted_urls.append(url)
        ann_id = int(url.rsplit("/", 1)[1])
        stored[:] = [a for a in stored if a["id"] != ann_id]
        return _Response()

    fake_requests = SimpleNamespace(
        get=fake_get,
        delete=fake_delete,
        exceptions=SimpleNamespace(HTTPError=RuntimeError),
    )
    monkeypatch.setattr("otava.grafana._requests_module", lambda: fake_requests)

    script_main(
        args=["--config-file", str(config_file), "remove-annotations", "--force", "remote1"]
    )

    assert deleted_urls == ["http://grafana.test/api/annotations/10"]
    assert [a["id"] for a in stored] == [20]
    assert get_params == [{"tags": ["otava", "change-point", "test:remote1"]}]
