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


@pytest.mark.parametrize(
    "before, after, direction, expected_percent",
    [
        # The mean before the change is zero
        (0, 5, -1, "n/a"),
        (0, 5, 1, None),
        (0, -5, 1, "n/a"),
        (0, -5, -1, None),
        # The mean before the change is negative
        (-10, -20, 1, "-100.0%"),
        (-10, -20, -1, None),
        (-10, -5, 1, None),
        (-10, -5, -1, " +50.0%"),
        (-10, 5, -1, "+150.0%"),
        # The mean before the change is positive
        (10, 5, 1, " -50.0%"),
        (10, 20, 1, None),
        (10, 0, 1, "-100.0%"),
        # A metric without a direction never regresses
        (0, 5, 0, None),
        (-10, -20, 0, None),
        (10, 5, 0, None),
    ],
)
def test_regressions_only_zero_and_negative_means(before, after, direction, expected_percent):
    series = Series(
        "test",
        branch=None,
        time=list(range(40)),
        metrics={"metric": Metric(direction, 1.0)},
        data={"metric": [before] * 20 + [after] * 20},
        attributes={},
    )
    change_points = series.analyze().change_points_by_time
    assert len(change_points) == 1

    output = Report(series, change_points).produce_report("test", ReportType.REGRESSIONS_ONLY)
    if expected_percent is None:
        assert output == "No regressions found in test."
    else:
        assert output.startswith("Regressions in test:")
        assert output.endswith(f"({expected_percent})")
