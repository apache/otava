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

import json

import pytest

from otava.report import Report, ReportType
from otava.series import Metric, Series


@pytest.fixture(scope="module")
def series():
    series1 = [1.02, 0.95, 0.99, 1.00, 1.12, 0.90, 0.50, 0.51, 0.48, 0.48, 0.55]
    series2 = [2.02, 2.03, 2.01, 2.04, 1.82, 1.85, 1.79, 1.81, 1.80, 1.76, 1.78]
    time = list(range(len(series1)))
    return Series(
        "test",
        branch=None,
        time=time,
        metrics={"series1": Metric(1, 1.0), "series2": Metric(1, 1.0)},
        data={"series1": series1, "series2": series2},
        attributes={},
    )


@pytest.fixture(scope="module")
def change_points(series):
    return series.analyze().change_points_by_time


@pytest.fixture(scope="module")
def report(series, change_points):
    return Report(series, change_points)


def test_report(series, change_points):
    report = Report(series, change_points)
    output = report.produce_report("test", ReportType.LOG)

    assert "series1" in output
    assert "series2" in output
    assert "1.02" in output
    assert "0.55" in output
    assert "2.02" in output
    assert "1.78" in output
    assert "-11.0%" in output
    assert "-49.4%" in output

    # 2 lines for the header
    # 1 line per each time point
    # 3 lines per each change point
    assert len(output.split("\n")) == len(series.time) + 2 + 3 * len(change_points)


def test_report_keeps_numeric_looking_text_attributes():
    versions = ["1.9", "1.10", "2.0"]
    commits = ["1234567", "0012345", "1234e56"]
    series = Series(
        "test",
        branch=None,
        time=[0, 1, 2],
        metrics={"metric": Metric(1, 1.0)},
        data={"metric": [1.0, 2.25, 3.5]},
        attributes={"version": versions, "commit": commits, "config_id": [1, 20, 300]},
    )
    output = Report(series, series.analyze().change_points_by_time).produce_report(
        "test", ReportType.LOG
    )
    lines = output.split("\n")[2:]
    rows = [line.split() for line in lines]
    # The time takes the first three columns
    assert [row[3] for row in rows] == versions
    assert [row[4] for row in rows] == commits
    assert [float(row[6]) for row in rows] == [1.0, 2.25, 3.5]
    # Numbers are still aligned to the right
    assert len({line.index(f" {n} ") + len(str(n)) for line, n in zip(lines, [1, 20, 300])}) == 1


def test_json_report(report):
    output = report.produce_report("test_name_from_config", ReportType.JSON)
    obj = json.loads(output)
    first_change = obj["test_name_from_config"][0]["changes"][0]
    assert first_change["forward_change_percent"] == "-11"
    assert first_change["backward_change_percent"] == "12"
    assert isinstance(first_change["mean_before"], str)
    expected = {
        "test_name_from_config": [
            {
                "attributes": {},
                "changes": [
                    {
                        "forward_change_percent": "-11",
                        "backward_change_percent": "12",
                        "index": 4,
                        "magnitude": "0.124108",
                        "mean_after": "1.801429",
                        "mean_before": "2.025000",
                        "metric": "series2",
                        "pvalue": "0.000000",
                        "stddev_after": "0.029114",
                        "stddev_before": "0.012910",
                    }
                ],
                "time": 4,
            },
            {
                "attributes": {},
                "changes": [
                    {
                        "forward_change_percent": "-49",
                        "backward_change_percent": "98",
                        "index": 6,
                        "magnitude": "0.977513",
                        "mean_after": "0.504000",
                        "mean_before": "0.996667",
                        "metric": "series1",
                        "pvalue": "0.000000",
                        "stddev_after": "0.028810",
                        "stddev_before": "0.073937",
                    }
                ],
                "time": 6,
            },
        ]
    }
    assert isinstance(obj, dict)
    assert obj == expected


def test_regression_only_report(report):
    output = report.produce_report("test_name_for_regression_only", ReportType.REGRESSIONS_ONLY)
    assert output


def test_simplereport_regression_only():
    s = Series(
        "t",
        None,
        list(range(11)),
        {"a": Metric(1, 1.0), "b": Metric(1, 1.0)},
        {
            "a": [1.02, 0.95, 0.99, 1.00, 1.12, 0.90, 0.50, 0.51, 0.48, 0.48, 0.55],
            "b": [2.02, 2.03, 2.01, 2.04, 1.82, 1.85, 1.79, 1.81, 1.80, 1.76, 1.78],
        },
        {},
    )
    out = Report(s, s.analyze().change_points_by_time).produce_report(
        "t", ReportType.REGRESSIONS_ONLY
    )
    print(out)
    assert "Regressions" in out
    assert "-11.0" in out
    assert "-49.4" in out


def _column_spans(underline: str):
    spans = []
    index = 0
    while index < len(underline):
        while index < len(underline) and underline[index] == " ":
            index += 1
        start = index
        while index < len(underline) and underline[index] != " ":
            index += 1
        if start < index:
            spans.append((start, index))
    return spans


def test_report_preserves_headers_when_stripped_metric_collides_with_time_or_attribute():
    series = Series(
        "test",
        branch=None,
        time=list(range(10)),
        metrics={
            "bench.time": Metric(-1, 1.0),
            "bench.commit": Metric(-1, 1.0),
            "bench.ops": Metric(1, 1.0),
        },
        data={
            "bench.time": [1.0] * 5 + [2.0] * 5,
            "bench.commit": [10.0] * 5 + [20.0] * 5,
            "bench.ops": [100.0] * 5 + [50.0] * 5,
        },
        attributes={"commit": [f"c{i}" for i in range(10)]},
    )

    output = Report(series, series.analyze().change_points_by_time).produce_report(
        "test", ReportType.LOG
    )
    lines = output.split("\n")
    spans = _column_spans(lines[1])

    assert [lines[0][start:end].strip() for start, end in spans] == [
        "time",
        "commit",
        "time",
        "commit",
        "ops",
    ]
    assert [lines[2][start:end].strip() for start, end in spans] == [
        "1970-01-01 00:00:00 +0000",
        "c0",
        "1",
        "10",
        "100",
    ]
    marker_line = lines[7]
    assert [bool(marker_line[start:end].strip()) for start, end in spans] == [
        False,
        False,
        True,
        True,
        True,
    ]


def test_report_preserves_time_and_attribute_columns_on_exact_name_collision():
    series = Series(
        "test",
        branch=None,
        time=list(range(10)),
        metrics={"time": Metric(-1, 1.0), "commit": Metric(-1, 1.0)},
        data={
            "time": [1.0] * 5 + [2.0] * 5,
            "commit": [10.0] * 5 + [20.0] * 5,
        },
        attributes={
            "commit": [f"000{i}" for i in range(10)],
            "time": [f"1.{i}0" for i in range(10)],
        },
    )

    output = Report(series, series.analyze().change_points_by_time).produce_report(
        "test", ReportType.LOG
    )
    lines = output.split("\n")
    spans = _column_spans(lines[1])

    assert [lines[0][start:end].strip() for start, end in spans] == [
        "time",
        "commit",
        "time",
        "time",
        "commit",
    ]
    assert [lines[2][start:end].strip() for start, end in spans] == [
        "1970-01-01 00:00:00 +0000",
        "0000",
        "1.00",
        "1",
        "10",
    ]
    marker_line = lines[7]
    assert [bool(marker_line[start:end].strip()) for start, end in spans] == [
        False,
        False,
        False,
        True,
        True,
    ]


def test_report_single_dotted_time_metric_keeps_both_headers():
    series = Series(
        "test",
        branch=None,
        time=list(range(10)),
        metrics={"query.time": Metric(-1, 1.0)},
        data={"query.time": [1.0] * 5 + [2.0] * 5},
        attributes={},
    )

    output = Report(series, series.analyze().change_points_by_time).produce_report(
        "test", ReportType.LOG
    )
    lines = output.split("\n")
    spans = _column_spans(lines[1])

    assert [lines[0][start:end].strip() for start, end in spans] == ["time", "time"]
    marker_line = lines[7]
    assert [bool(marker_line[start:end].strip()) for start, end in spans] == [False, True]


def test_report_empty_series_preserves_colliding_headers():
    series = Series(
        "test",
        branch=None,
        time=[],
        metrics={"time": Metric(-1, 1.0)},
        data={"time": []},
        attributes={"commit": []},
    )

    output = Report(series, series.analyze().change_points_by_time).produce_report(
        "test", ReportType.LOG
    )
    lines = output.split("\n")
    spans = _column_spans(lines[1])

    assert [lines[0][start:end].strip() for start, end in spans] == ["time", "commit", "time"]
