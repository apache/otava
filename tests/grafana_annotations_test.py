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

from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import requests
from pytz import UTC

from otava.grafana import Annotation, Grafana, GrafanaConfig, GrafanaError
from otava.main import Otava
from otava.test_config import GraphiteMetric, GraphiteTestConfig

START = datetime(2026, 1, 1, tzinfo=UTC)
GRAFANA_CONFIG = GrafanaConfig("http://grafana.test/", "user", "password")


class FakeGrafanaServer:
    """Answers the annotation requests like Grafana, including its default limit of 100."""

    def __init__(self):
        self.annotations = {}
        self.next_id = 1
        self.status = 200
        self.limits = []

    def respond(self, body):
        response = requests.Response()
        response.status_code = self.status
        response.json = lambda: body
        return response

    def get(self, url, params, auth):
        self.limits.append(params.get("limit"))
        found = [
            a
            for a in self.annotations.values()
            if set(params.get("tags", [])) <= set(a["tags"])
            and params.get("from", a["time"]) <= a["time"] <= params.get("to", a["time"])
        ]
        found.sort(key=lambda a: a["time"], reverse=True)
        return self.respond(found[: params.get("limit") or 100])

    def post(self, url, json, auth):
        self.annotations[self.next_id] = {**json, "id": self.next_id}
        self.next_id += 1
        return self.respond({})

    def delete(self, url, auth):
        del self.annotations[int(url.rsplit("/", 1)[1])]
        return self.respond({})

    def times(self):
        return Counter(a["time"] for a in self.annotations.values())


@pytest.fixture
def server(monkeypatch):
    server = FakeGrafanaServer()
    for method in ("get", "post", "delete"):
        monkeypatch.setattr(requests, method, getattr(server, method))
    return server


def add_annotations(count, step=timedelta(hours=1), tags=("otava", "change-point")):
    Grafana(GRAFANA_CONFIG).create_annotations(
        *(Annotation(None, START + i * step, "", list(tags)) for i in range(count))
    )


def update(hours):
    """Runs the Grafana update for a metric with change points at the given hours"""
    test = GraphiteTestConfig(
        "test", "prefix", [GraphiteMetric("metric", 1, 1.0, "suffix", [])], [], []
    )
    times = [int((START + timedelta(hours=h)).timestamp()) for h in hours]
    series = SimpleNamespace(
        time=lambda: [int(START.timestamp()), int((START + timedelta(days=365)).timestamp())],
        branch_name=lambda: None,
        change_points={"metric": [SimpleNamespace(time=t, attributes={}) for t in times]},
    )
    Otava(SimpleNamespace(grafana=GRAFANA_CONFIG)).update_grafana_annotations(test, series)


def remove(force=True):
    Otava(SimpleNamespace(grafana=GRAFANA_CONFIG)).remove_grafana_annotations(None, force)


@pytest.mark.parametrize("count", [0, 1, 100, 101, 999, 1000, 1001, 10000, 10001])
@pytest.mark.parametrize("step", [timedelta(minutes=1), timedelta(0)])
def test_fetch_returns_every_annotation_once(server, count, step):
    add_annotations(count, step)

    annotations = Grafana(GRAFANA_CONFIG).fetch_annotations(None, None, ["otava"])

    assert sorted(a.id for a in annotations) == list(range(1, count + 1))


def test_fetch_needs_one_request_for_a_short_answer(server):
    add_annotations(999)
    Grafana(GRAFANA_CONFIG).fetch_annotations(None, None)
    assert server.limits == [1000]


def test_fetch_keeps_filters_when_asking_again(server):
    add_annotations(1500)
    add_annotations(1500, tags=["other"])

    annotations = Grafana(GRAFANA_CONFIG).fetch_annotations(
        START + timedelta(hours=100), START + timedelta(hours=1299), ["otava"]
    )

    assert server.limits == [1000, 10000]
    assert sorted(a.id for a in annotations) == list(range(101, 1301))


def test_fetch_reports_server_error(server):
    server.status = 500
    with pytest.raises(GrafanaError, match="500"):
        Grafana(GRAFANA_CONFIG).fetch_annotations(None, None)


def test_repeated_update_does_not_add_duplicates(server):
    update(range(120))
    expected = server.times()
    assert len(expected) == 120

    update(range(120))

    assert server.times() == expected
    assert set(expected.values()) == {1}


def test_update_removes_outdated_annotations_beyond_the_first_100(server):
    update(range(120))
    update(range(10, 130))

    # Grafana lists the newest first, so the outdated ones are at the end of the answer
    first, last = START + timedelta(hours=10), START + timedelta(hours=129)
    assert len(server.annotations) == 120
    assert min(server.times()) == first.timestamp() * 1000
    assert max(server.times()) == last.timestamp() * 1000


def test_remove_deletes_every_otava_annotation(server):
    add_annotations(250)
    add_annotations(3, tags=["other"])

    remove()

    assert [a["tags"] for a in server.annotations.values()] == [["other"]] * 3


@pytest.mark.parametrize("answer, remaining", [("y", 0), ("n", 250)])
def test_remove_asks_with_the_full_count(server, monkeypatch, capsys, answer, remaining):
    add_annotations(250)
    monkeypatch.setattr("builtins.input", lambda: answer)

    remove(force=False)

    assert "remove 250 annotations" in capsys.readouterr().out
    assert len(server.annotations) == remaining


def test_remove_without_annotations(server):
    remove()
    assert server.annotations == {}
