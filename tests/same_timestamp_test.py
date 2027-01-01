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

"""Several runs can share one timestamp, for example if only the date is stored."""

import json

import pytest

from otava.change_point_divisive.base import (
    BaseStats,
    ChangePoint,
    ChangePointGroup,
    ChangePointsByMetric,
    ChangePointsByTime,
)
from otava.report import Report, ReportType
from otava.series import AnalysisOptions, AnalyzedSeries, Metric, Series
from otava.slack import SlackNotification

DAY_1 = 1700006400
DAY_2 = DAY_1 + 86400


def steps(*levels):
    """Six values for each level"""
    return [level + noise for level in levels for noise in [0, 1] * 3]


def make_series(data):
    length = len(next(iter(data.values())))
    return Series(
        "test",
        branch=None,
        time=[DAY_1] * 5 + [DAY_2] * (length - 5),
        metrics={name: Metric(-1, 1.0) for name in data},
        data=data,
        attributes={"commit": [f"c{i}" for i in range(length)]},
    )


CASES = {
    "one metric, two changes": (
        {"a": steps(10, 20, 30)},
        [{"a": 6}, {"a": 12}],
    ),
    "one metric, three changes": (
        {"a": steps(10, 20, 30, 40)},
        [{"a": 6}, {"a": 12}, {"a": 18}],
    ),
    "two metrics, different runs": (
        {"a": steps(10, 10, 20), "b": steps(10, 20, 20)},
        [{"b": 6}, {"a": 12}],
    ),
    "two metrics, same runs": (
        {"a": steps(10, 20, 30), "b": steps(50, 70, 90)},
        [{"a": 6, "b": 6}, {"a": 12, "b": 12}],
    ),
    "two metrics, only the second changes twice": (
        {"b": steps(10, 10, 20), "a": steps(10, 20, 30)},
        [{"a": 6}, {"b": 12, "a": 12}],
    ),
    "two metrics, one shared run": (
        {"a": steps(10, 20, 20, 30), "b": steps(50, 50, 70, 90)},
        [{"a": 6}, {"b": 12}, {"a": 18, "b": 18}],
    ),
}


@pytest.fixture(params=CASES.values(), ids=CASES.keys())
def case(request):
    data, expected = request.param
    return make_series(data), expected


def indexes(groups):
    return [{metric: cp.index for metric, cp in group.changes.items()} for group in groups]


def percentages(series, run):
    """Each test series only goes up, so every change of a run is a regression."""
    result = []
    for values in series.data.values():
        before, after = values[run - 6], values[run]
        if before != after:
            result.append(round((after + 0.5) / (before + 0.5) * 100 - 100))
    return result


def test_one_group_per_run(case):
    series, expected = case
    groups = series.analyze().change_points_by_time
    assert indexes(groups) == expected
    for group, changes in zip(groups, expected):
        run = next(iter(changes.values()))
        assert group.time == DAY_2
        assert group.attributes == {"commit": f"c{run}"}


def test_original_edivisive():
    # This algorithm needs more values per level to find both changes
    series = make_series({"a": steps(*[10] * 5, *[20] * 5, *[60] * 5)})
    groups = series.analyze(AnalysisOptions(orig_edivisive=True)).change_points_by_time
    assert indexes(groups) == [{"a": 30}, {"a": 60}]


def test_json_round_trip(case):
    series, expected = case
    analyzed = series.analyze()
    restored = AnalyzedSeries.from_json(json.loads(json.dumps(analyzed.to_json())))
    assert indexes(restored.change_points_by_time) == expected
    assert restored.to_json() == analyzed.to_json()


def test_append_after_shared_timestamps():
    analyzed = make_series({"a": steps(10, 20, 30)}).analyze()
    analyzed.append([DAY_2 + 86400] * 6, {"a": steps(60)}, {"commit": ["new"] * 6})
    assert indexes(analyzed.change_points_by_time) == [{"a": 6}, {"a": 12}, {"a": 18}]


def test_log_report(case):
    series, expected = case
    report = Report(series, series.analyze().change_points_by_time)
    lines = report.produce_report("test", ReportType.LOG).split("\n")[2:]
    # Each change point is three lines, right above the run where the change started
    for number, changes in enumerate(expected):
        run = next(iter(changes.values()))
        position = run + 3 * number
        assert lines[position].count("·") and lines[position] == lines[position + 2]
        assert lines[position + 1].count("%") == len(changes)
        assert f" c{run} " in lines[position + 3]
    assert len(lines) == len(series.time) + 3 * len(expected)


def test_json_report(case):
    series, expected = case
    report = Report(series, series.analyze().change_points_by_time)
    groups = json.loads(report.produce_report("test", ReportType.JSON))["test"]
    assert [{c["metric"]: c["index"] for c in g["changes"]} for g in groups] == expected
    assert [g["attributes"]["commit"] for g in groups] == [
        f"c{next(iter(changes.values()))}" for changes in expected
    ]


def test_regressions_only_report(case):
    series, expected = case
    report = Report(series, series.analyze().change_points_by_time)
    lines = report.produce_report("test", ReportType.REGRESSIONS_ONLY).split("\n")[1:]
    for changes in expected:
        assert lines.pop(0).startswith("2023-11-16")
        assert [lines.pop(0).split(":")[0].strip() for _ in changes] == list(changes)
    assert not lines


def test_slack_report(case):
    series, expected = case
    (blocks,) = SlackNotification({"test": series.analyze()}).create_dispatches()
    titles = [b["text"]["text"] for b in blocks if "text" in b and b["type"] == "section"]
    assert titles == ["*2023-11-16 00:00:00*"]
    fields = [field["text"] for b in blocks for field in b.get("fields", [])]
    assert fields[::2] == ["*test*"] * len(expected)
    assert fields[1::2] == [
        "".join(
            f":red_circle: *{metric}*: {percent}%\n"
            for metric, percent in zip(changes, percentages(series, next(iter(changes.values()))))
        )
        for changes in expected
    ]


def make_group(time, **changes):
    stats = BaseStats.calculate([1.0, 1.0], [5.0, 5.0], 0.01)
    return ChangePointGroup(
        time=time,
        attributes={},
        changes={
            metric: ChangePoint(index=index, qhat=1.0, stats=stats, metric=metric)
            for metric, index in changes.items()
        },
    )


@pytest.mark.parametrize("view_class", [ChangePointsByTime, ChangePointsByMetric])
@pytest.mark.parametrize("method", ["append", "extend", "from_list"])
def test_containers_keep_all_change_points(view_class, method):
    groups = [make_group(1.0, a=3, b=3), make_group(1.0, a=5), make_group(1.0, a=7, b=7)]
    if method == "from_list":
        change_points = view_class.from_list(groups)
    else:
        change_points = view_class()
        if method == "extend":
            change_points.extend(groups)
        else:
            for group in groups:
                change_points.append(group)

    expected = [{"a": 3, "b": 3}, {"a": 5}, {"a": 7, "b": 7}]
    for view in (change_points, change_points.copy(), change_points.pivot().pivot()):
        assert indexes(view.by_time()) == expected
        assert indexes(view.select_metrics("a")) == [{"a": 3}, {"a": 5}, {"a": 7}]
        assert [cp.index for cp in view.get_change_points_for_metric("b")] == [3, 7]


@pytest.mark.parametrize("index", [3, 2])
def test_same_time_needs_a_later_index(index):
    with pytest.raises(KeyError):
        ChangePointsByTime.from_list([make_group(1.0, a=3), make_group(1.0, a=index)])
    for method in ("append", "extend"):
        change_points = ChangePointsByMetric.from_list([make_group(1.0, a=3)])
        group = make_group(1.0, a=index)
        with pytest.raises(ValueError):
            getattr(change_points, method)(group if method == "append" else [group])
