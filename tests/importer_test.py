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

import pytest
import pytz

from otava.csv_options import CsvOptions
from otava.graphite import DataSelector
from otava.importer import (
    BigQueryImporter,
    CsvImporter,
    DataImportError,
    HistoStatImporter,
    InfluxDBImporter,
    JsonImporter,
    PostgresImporter,
)
from otava.test_config import (
    BigQueryMetric,
    BigQueryTestConfig,
    CsvMetric,
    CsvTestConfig,
    GraphiteMetric,
    GraphiteTestConfig,
    HistoStatTestConfig,
    InfluxDBMetric,
    InfluxDBTestConfig,
    JsonTestConfig,
    PostgresMetric,
    PostgresTestConfig,
    TestConfigError,
    create_test_config,
)

SAMPLE_CSV = "tests/resources/sample.csv"


def csv_test_config(file, csv_options=None):
    return CsvTestConfig(
        name="test",
        file=file,
        csv_options=csv_options if csv_options else CsvOptions(),
        time_column="time",
        metrics=[CsvMetric("m1", 1, 1.0, "metric1"), CsvMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )


def data_selector():
    selector = DataSelector()
    selector.since_time = datetime(1970, 1, 1, 1, 1, 1, tzinfo=pytz.UTC)
    return selector


def test_import_csv():
    test = csv_test_config(SAMPLE_CSV)
    importer = CsvImporter()
    series = importer.fetch_data(test_conf=test, selector=data_selector())
    assert len(series.data.keys()) == 2
    assert len(series.time) == 10
    assert len(series.data["m1"]) == 10
    assert len(series.data["m2"]) == 10
    assert len(series.attributes["commit"]) == 10


def test_import_csv_with_metrics_filter():
    test = csv_test_config(SAMPLE_CSV)
    importer = CsvImporter()
    selector = data_selector()
    selector.metrics = ["m2"]
    series = importer.fetch_data(test, selector=selector)
    assert len(series.data.keys()) == 1
    assert len(series.time) == 10
    assert len(series.data["m2"]) == 10
    assert series.metrics["m2"].scale == 5.0


def test_import_csv_with_time_filter():
    test = csv_test_config(SAMPLE_CSV)
    importer = CsvImporter()
    selector = data_selector()
    tz = pytz.timezone("Etc/GMT+1")
    selector.since_time = datetime(2024, 1, 5, 0, 0, 0, tzinfo=tz)
    selector.until_time = datetime(2024, 1, 7, 0, 0, 0, tzinfo=tz)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.data.keys()) == 2
    assert len(series.time) == 2
    assert len(series.data["m1"]) == 2
    assert len(series.data["m2"]) == 2


def test_import_csv_with_unix_timestamps():
    test = csv_test_config(SAMPLE_CSV)
    importer = CsvImporter()
    series = importer.fetch_data(test_conf=test, selector=data_selector())
    assert len(series.data.keys()) == 2
    assert len(series.time) == 10
    assert len(series.data["m1"]) == 10
    assert len(series.data["m2"]) == 10
    ts = datetime(2024, 1, 1, 2, 0, 0, tzinfo=pytz.UTC).timestamp()
    assert series.time[0] == ts


def test_import_csv_semicolon_sep():
    options = CsvOptions()
    options.delimiter = ";"
    test = csv_test_config("tests/resources/sample-semicolons.csv", options)
    importer = CsvImporter()
    series = importer.fetch_data(test_conf=test, selector=data_selector())
    assert len(series.data.keys()) == 2
    assert len(series.time) == 10
    assert len(series.data["m1"]) == 10
    assert len(series.data["m2"]) == 10
    assert len(series.attributes["commit"]) == 10


def test_import_csv_last_n_points():
    test = csv_test_config(SAMPLE_CSV)
    importer = CsvImporter()
    selector = data_selector()
    selector.last_n_points = 5
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 5
    assert len(series.data["m2"]) == 5
    assert len(series.attributes["commit"]) == 5


def test_import_histostat():
    test = HistoStatTestConfig(name="test", file="tests/resources/histostat.csv")
    importer = HistoStatImporter()
    series = importer.fetch_data(test, selector=data_selector())
    assert len(series.time) == 3
    assert len(series.data["initialize.result-success.count"]) == 3


def test_import_histostat_last_n_points():
    test = HistoStatTestConfig(name="test", file="tests/resources/histostat.csv")
    importer = HistoStatImporter()
    selector = data_selector()
    selector.last_n_points = 2
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 2
    assert len(series.data["initialize.result-success.count"]) == 2


@pytest.mark.parametrize(
    "since,until,token_count,success_count",
    [(30, 35, 4614, 47403), (27, 28, 2028, 6930)],
)
def test_import_histostat_time_range(since, until, token_count, success_count):
    test = HistoStatTestConfig(name="test", file="tests/resources/histostat.csv")
    selector = data_selector()
    selector.since_time = datetime(2022, 4, 7, 17, 25, since, tzinfo=pytz.UTC)
    selector.until_time = datetime(2022, 4, 7, 17, 25, until, tzinfo=pytz.UTC)
    selector.last_n_points = 2

    series = HistoStatImporter().fetch_data(test, selector)

    assert series.time == [int(selector.since_time.timestamp())]
    assert series.data["initialize.tokenfiller.count"] == [token_count]
    assert series.data["initialize.result-success.count"] == [success_count]


@pytest.mark.parametrize(
    "since_us,until_us,counts",
    [(794000, 795000, [6930]), (0, 794000, [])],
)
def test_import_histostat_fractional_boundaries(since_us, until_us, counts):
    test = HistoStatTestConfig(name="test", file="tests/resources/histostat.csv")
    # StartTime ends in 25.178 and the first tag starts 2.616 seconds later.
    second = datetime(2022, 4, 7, 17, 25, 27, tzinfo=pytz.UTC)
    selector = data_selector()
    selector.since_time = second.replace(microsecond=since_us)
    selector.until_time = second.replace(microsecond=until_us)

    series = HistoStatImporter().fetch_data(test, selector)

    assert series.data["initialize.result-success.count"] == counts


def test_import_histostat_invalid_time_range():
    test = HistoStatTestConfig(name="test", file="tests/resources/histostat.csv")
    selector = data_selector()
    selector.since_time, selector.until_time = selector.until_time, selector.since_time
    with pytest.raises(DataImportError) as exc_info:
        HistoStatImporter().fetch_data(test, selector)
    assert "Invalid time range" in exc_info.value.message


class MockPostgres:
    def fetch_data(self, query: str, params: tuple = None):
        return (
            ["time", "metric1", "metric2", "commit"],
            [
                (datetime(2022, 7, 1, 15, 11, tzinfo=pytz.UTC), 2, 3, "aaabbb"),
                (datetime(2022, 7, 2, 16, 22, tzinfo=pytz.UTC), 5, 6, "cccddd"),
                (datetime(2022, 7, 3, 17, 13, tzinfo=pytz.UTC), 2, 3, "aaaccc"),
                (datetime(2022, 7, 4, 18, 24, tzinfo=pytz.UTC), 5, 6, "ccc123"),
                (datetime(2022, 7, 5, 19, 15, tzinfo=pytz.UTC), 2, 3, "aaa493"),
                (datetime(2022, 7, 6, 20, 26, tzinfo=pytz.UTC), 5, 6, "cccfgl"),
                (datetime(2022, 7, 7, 21, 17, tzinfo=pytz.UTC), 2, 3, "aaalll"),
                (datetime(2022, 7, 8, 22, 28, tzinfo=pytz.UTC), 5, 6, "cccccc"),
                (datetime(2022, 7, 9, 23, 19, tzinfo=pytz.UTC), 2, 3, "aadddd"),
                (datetime(2022, 7, 10, 9, 29, tzinfo=pytz.UTC), 5, 6, "cciiii"),
            ],
        )


def test_import_postgres():
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1"), PostgresMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )
    importer = PostgresImporter(MockPostgres())
    series = importer.fetch_data(test_conf=test, selector=data_selector())
    assert len(series.data.keys()) == 2
    assert len(series.time) == 10
    assert len(series.data["m1"]) == 10
    assert len(series.data["m2"]) == 10
    assert len(series.attributes["commit"]) == 10
    assert series.metrics["m2"].scale == 5.0


def test_import_postgres_with_time_filter():
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1"), PostgresMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )

    importer = PostgresImporter(MockPostgres())
    selector = DataSelector()
    tz = pytz.timezone("Etc/GMT+1")
    selector.since_time = datetime(2022, 7, 8, 0, 0, 0, tzinfo=tz)
    selector.until_time = datetime(2022, 7, 10, 0, 0, 0, tzinfo=tz)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.data.keys()) == 2
    assert len(series.time) == 2
    assert len(series.data["m1"]) == 2
    assert len(series.data["m2"]) == 2


def test_import_postgres_last_n_points():
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1"), PostgresMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )

    importer = PostgresImporter(MockPostgres())
    selector = data_selector()
    selector.last_n_points = 5
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 5
    assert len(series.data["m2"]) == 5
    assert len(series.attributes["commit"]) == 5


class MockBigQuery:
    def fetch_data(self, query: str, params=None):
        return (
            ["time", "metric1", "metric2", "commit"],
            [
                (datetime(2022, 7, 1, 15, 11, tzinfo=pytz.UTC), 2, 3, "aaabbb"),
                (datetime(2022, 7, 2, 16, 22, tzinfo=pytz.UTC), 5, 6, "cccddd"),
                (datetime(2022, 7, 3, 17, 13, tzinfo=pytz.UTC), 2, 3, "aaaccc"),
                (datetime(2022, 7, 4, 18, 24, tzinfo=pytz.UTC), 5, 6, "ccc123"),
                (datetime(2022, 7, 5, 19, 15, tzinfo=pytz.UTC), 2, 3, "aaa493"),
                (datetime(2022, 7, 6, 20, 26, tzinfo=pytz.UTC), 5, 6, "cccfgl"),
                (datetime(2022, 7, 7, 21, 17, tzinfo=pytz.UTC), 2, 3, "aaalll"),
                (datetime(2022, 7, 8, 22, 28, tzinfo=pytz.UTC), 5, 6, "cccccc"),
                (datetime(2022, 7, 9, 23, 19, tzinfo=pytz.UTC), 2, 3, "aadddd"),
                (datetime(2022, 7, 10, 9, 29, tzinfo=pytz.UTC), 5, 6, "cciiii"),
            ],
        )


@pytest.mark.parametrize(
    "test_type, importer",
    [
        ("postgres", PostgresImporter(MockPostgres())),
        ("bigquery", BigQueryImporter(MockBigQuery())),
    ],
)
def test_import_sql_with_list_of_metrics(test_type, importer):
    test = create_test_config(
        "test",
        {
            "type": test_type,
            "query": "SELECT * FROM sample;",
            "metrics": ["metric1", "metric2"],
            "attributes": ["commit"],
        },
    )
    series = importer.fetch_data(test, selector=data_selector())
    assert series.data == {"metric1": [2, 5] * 5, "metric2": [3, 6] * 5}


def test_import_bigquery():
    test = BigQueryTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[BigQueryMetric("m1", 1, 1.0, "metric1"), BigQueryMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )
    importer = BigQueryImporter(MockBigQuery())
    series = importer.fetch_data(test_conf=test, selector=data_selector())
    assert len(series.data.keys()) == 2
    assert len(series.time) == 10
    assert len(series.data["m1"]) == 10
    assert len(series.data["m2"]) == 10
    assert len(series.attributes["commit"]) == 10
    assert series.metrics["m2"].scale == 5.0


def test_import_bigquery_with_time_filter():
    test = BigQueryTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[BigQueryMetric("m1", 1, 1.0, "metric1"), BigQueryMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )

    importer = BigQueryImporter(MockBigQuery())
    selector = DataSelector()
    tz = pytz.timezone("Etc/GMT+1")
    selector.since_time = datetime(2022, 7, 8, 0, 0, 0, tzinfo=tz)
    selector.until_time = datetime(2022, 7, 10, 0, 0, 0, tzinfo=tz)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.data.keys()) == 2
    assert len(series.time) == 2
    assert len(series.data["m1"]) == 2
    assert len(series.data["m2"]) == 2


def test_import_bigquery_last_n_points():
    test = BigQueryTestConfig(
        name="test",
        query="SELECT * FROM sample;",
        time_column="time",
        metrics=[BigQueryMetric("m1", 1, 1.0, "metric1"), BigQueryMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )

    importer = BigQueryImporter(MockBigQuery())
    selector = data_selector()
    selector.last_n_points = 5
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 5
    assert len(series.data["m2"]) == 5
    assert len(series.attributes["commit"]) == 5


def test_graphite_substitutes_branch():
    config = GraphiteTestConfig(
        name="test",
        prefix="perf.%{BRANCH}.test",
        metrics=[GraphiteMetric("m1", 1, 1.0, "metric1", annotate=[])],
        tags=[],
        annotate=[]
    )
    assert config.get_path("feature-x", "m1") == "perf.feature-x.test.metric1"


def test_graphite_branch_placeholder_without_branch_raises_error():
    """Test that using %{BRANCH} in prefix without --branch raises an error."""
    config = GraphiteTestConfig(
        name="branch-test",
        prefix="perf.%{BRANCH}.test",
        metrics=[GraphiteMetric("m1", 1, 1.0, "metric1", annotate=[])],
        tags=[],
        annotate=[],
    )
    with pytest.raises(TestConfigError) as exc_info:
        config.get_path(None, "m1")
    assert "branch-test" in exc_info.value.message
    assert "%{BRANCH}" in exc_info.value.message
    assert "--branch" in exc_info.value.message


def test_postgres_branch_placeholder_without_branch_raises_error():
    """Test that using %{BRANCH} in query without --branch raises an error."""
    test = PostgresTestConfig(
        name="branch-test",
        query="SELECT * FROM results WHERE branch = '%{BRANCH}';",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1")],
        attributes=["commit"],
    )
    importer = PostgresImporter(MockPostgres())
    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(test_conf=test, selector=data_selector())
    assert "branch-test" in exc_info.value.message
    assert "%{BRANCH}" in exc_info.value.message
    assert "--branch" in exc_info.value.message


def test_bigquery_branch_placeholder_without_branch_raises_error():
    """Test that using %{BRANCH} in query without --branch raises an error."""
    test = BigQueryTestConfig(
        name="branch-test",
        query="SELECT * FROM results WHERE branch = '%{BRANCH}';",
        time_column="time",
        metrics=[BigQueryMetric("m1", 1, 1.0, "metric1")],
        attributes=["commit"],
    )
    importer = BigQueryImporter(MockBigQuery())
    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(test_conf=test, selector=data_selector())
    assert "branch-test" in exc_info.value.message
    assert "%{BRANCH}" in exc_info.value.message
    assert "--branch" in exc_info.value.message


class RecordingPostgres(MockPostgres):
    """MockPostgres that records (query, params) passed by the importer."""

    def __init__(self):
        self.calls = []

    def fetch_data(self, query: str, params: tuple = None):
        self.calls.append((query, params))
        return super().fetch_data(query, params)


def test_import_postgres_with_branch_substitution():
    """Test that %{BRANCH} is replaced with a parameterized query placeholder."""
    postgres = RecordingPostgres()
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM results WHERE branch = '%{BRANCH}' ORDER BY time;",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1"), PostgresMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit"],
    )
    selector = data_selector()
    selector.branch = "3.5"
    series = PostgresImporter(postgres).fetch_data(test_conf=test, selector=selector)

    query, params = postgres.calls[0]
    assert "%{BRANCH}" not in query
    assert query == "SELECT * FROM results WHERE branch = '%s' ORDER BY time;"
    assert params == ("3.5",)
    assert series.branch == "3.5"
    assert len(series.time) == 10


def test_import_postgres_with_multiple_branch_placeholders():
    """Test that each %{BRANCH} occurrence contributes one query parameter."""
    postgres = RecordingPostgres()
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM results WHERE branch = '%{BRANCH}' OR parent_branch = '%{BRANCH}';",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1")],
        attributes=["commit"],
    )
    selector = data_selector()
    selector.branch = "3.5"
    PostgresImporter(postgres).fetch_data(test_conf=test, selector=selector)

    query, params = postgres.calls[0]
    assert query.count("%s") == 2
    assert params == ("3.5", "3.5")


def test_import_postgres_without_branch_passes_no_params():
    """Test that a query without %{BRANCH} is executed with no parameters."""
    postgres = RecordingPostgres()
    test = PostgresTestConfig(
        name="test",
        query="SELECT * FROM results;",
        time_column="time",
        metrics=[PostgresMetric("m1", 1, 1.0, "metric1")],
        attributes=["commit"],
    )
    PostgresImporter(postgres).fetch_data(test_conf=test, selector=data_selector())

    query, params = postgres.calls[0]
    assert query == "SELECT * FROM results;"
    assert params is None


def test_import_bigquery_with_branch_substitution():
    """Test that %{BRANCH} is replaced with a named BigQuery query parameter."""
    pytest.importorskip("google.cloud.bigquery")

    class RecordingBigQuery(MockBigQuery):
        def __init__(self):
            self.calls = []

        def fetch_data(self, query: str, params=None):
            self.calls.append((query, params))
            return super().fetch_data(query, params)

    bigquery = RecordingBigQuery()
    test = BigQueryTestConfig(
        name="test",
        query="SELECT * FROM results WHERE branch = '%{BRANCH}' ORDER BY time;",
        time_column="time",
        metrics=[BigQueryMetric("m1", 1, 1.0, "metric1")],
        attributes=["commit"],
    )
    selector = data_selector()
    selector.branch = "3.5"
    series = BigQueryImporter(bigquery).fetch_data(test_conf=test, selector=selector)

    query, params = bigquery.calls[0]
    assert "%{BRANCH}" not in query
    assert query == "SELECT * FROM results WHERE branch = '@branch' ORDER BY time;"
    assert len(params) == 1
    assert params[0].name == "branch"
    assert params[0].type_ == "STRING"
    assert params[0].value == "3.5"
    assert series.branch == "3.5"
    assert len(series.time) == 10


# CSV branch handling tests

SAMPLE_SINGLE_BRANCH_CSV = "tests/resources/sample_single_branch.csv"
SAMPLE_MULTI_BRANCH_CSV = "tests/resources/sample_multi_branch.csv"


def csv_test_config_with_branch(file):
    """Create a CSV test config that includes the branch column in attributes."""
    return CsvTestConfig(
        name="test",
        file=file,
        csv_options=CsvOptions(),
        time_column="time",
        metrics=[CsvMetric("m1", 1, 1.0, "metric1"), CsvMetric("m2", 1, 5.0, "metric2")],
        attributes=["commit", "branch"],
    )


def test_csv_no_branch_no_branch_column():
    """No --branch specified and no branch column in CSV - should succeed."""
    importer = CsvImporter()
    series = importer.fetch_data(csv_test_config(SAMPLE_CSV), data_selector())
    assert len(series.time) == 10
    assert series.branch is None


def test_csv_no_branch_single_branch_in_column():
    """: No --branch specified but CSV has branch column with single value - should succeed."""
    importer = CsvImporter()
    series = importer.fetch_data(csv_test_config_with_branch(SAMPLE_SINGLE_BRANCH_CSV), data_selector())
    assert len(series.time) == 5
    assert series.branch is None


def test_csv_no_branch_multiple_branches_raises_error():
    """No --branch specified but CSV has branch column with multiple values - should error."""
    importer = CsvImporter()
    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(csv_test_config_with_branch(SAMPLE_MULTI_BRANCH_CSV), data_selector())

    error_msg = exc_info.value.message
    assert "multiple branches" in error_msg
    assert "--branch" in error_msg
    assert "main" in error_msg
    assert "feature-x" in error_msg
    assert "feature-y" in error_msg


def test_csv_branch_specified_no_branch_column_raises_error():
    """--branch specified but CSV has no branch column - should error."""
    importer = CsvImporter()
    selector = data_selector()
    selector.branch = "main"

    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(csv_test_config(SAMPLE_CSV), selector)

    error_msg = exc_info.value.message
    assert "--branch was specified" in error_msg
    assert "branch" in error_msg
    assert "column" in error_msg


def test_csv_branch_specified_filters_rows():
    """--branch specified and CSV has branch column - should filter rows."""
    importer = CsvImporter()

    # Filter by 'main' branch
    selector = data_selector()
    selector.branch = "main"
    series = importer.fetch_data(csv_test_config_with_branch(SAMPLE_MULTI_BRANCH_CSV), selector)
    assert len(series.time) == 4  # rows 1, 2, 5, 8 have 'main'
    assert series.branch == "main"

    # Filter by 'feature-x' branch
    selector = data_selector()
    selector.branch = "feature-x"
    series = importer.fetch_data(csv_test_config_with_branch(SAMPLE_MULTI_BRANCH_CSV), selector)
    assert len(series.time) == 2  # rows 3, 4 have 'feature-x'
    assert series.branch == "feature-x"

    # Filter by 'feature-y' branch
    selector = data_selector()
    selector.branch = "feature-y"
    series = importer.fetch_data(csv_test_config_with_branch(SAMPLE_MULTI_BRANCH_CSV), selector)
    assert len(series.time) == 2  # rows 6, 7 have 'feature-y'
    assert series.branch == "feature-y"


def test_import_json_with_time_filter():
    test = JsonTestConfig(name="test", file="otava/examples/json/data/sample.json", base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 2, 0, 0, 0, tzinfo=pytz.UTC)
    selector.until_time = datetime(2024, 4, 4, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 2
    assert series.time[0] == 1712016000
    assert series.time[1] == 1712102400
    assert series.data["throughput"] == [101.0, 99.0]


def test_import_json_with_since_only():
    test = JsonTestConfig(name="test", file="otava/examples/json/data/sample.json", base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 5, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 3
    assert series.time[0] == 1712275200
    assert series.data["throughput"] == [180.0, 185.0, 190.0]


def test_import_json_without_time_filter():
    test = JsonTestConfig(name="test", file="otava/examples/json/data/sample.json", base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 1, 1, 0, 0, 0, tzinfo=pytz.UTC)
    selector.until_time = datetime(2024, 12, 31, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert len(series.time) == 7


@pytest.mark.parametrize(
    "run_metrics, last_n_points, error",
    [
        ([[100.0], []], 2, "missing metric"),
        ([[100.0, 110.0], [120.0]], 2, "duplicate metric"),
        ([[100.0, 110.0], []], 2, "duplicate metric"),
        ([[100.0], []], 1, "missing metric"),
    ],
    ids=["missing", "duplicate", "balanced-counts", "truncated"],
)
def test_import_json_rejects_misaligned_metrics(tmp_path, run_metrics, last_n_points, error):
    import json

    sample = tmp_path / "misaligned.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "timestamp": 1711929600 + index * 86400,
                    "metrics": [{"name": "throughput", "value": value} for value in values],
                }
                for index, values in enumerate(run_metrics)
            ]
        )
    )
    test = JsonTestConfig(name="my_benchmark", file=str(sample), base_branch=None)
    selector = data_selector()
    selector.last_n_points = last_n_points
    with pytest.raises(DataImportError) as exc_info:
        JsonImporter().fetch_data(test, selector=selector)
    assert error in exc_info.value.message
    assert "throughput" in exc_info.value.message
    assert "my_benchmark" in exc_info.value.message
    assert "2024-04-0" in exc_info.value.message


def test_import_json_validates_only_selected_metrics_and_runs(tmp_path):
    import json

    sample = tmp_path / "selected.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "timestamp": 1711929600,
                    "attributes": {"branch": "dev"},
                    "metrics": [{"name": "latency", "value": 10.0}],
                },
                {
                    "timestamp": 1712016000,
                    "attributes": {"branch": "main"},
                    "metrics": [{"name": "throughput", "value": 100.0}],
                },
                {
                    "timestamp": 1712102400,
                    "attributes": {"branch": "main"},
                    "metrics": [
                        {"name": "throughput", "value": 110.0},
                        {"name": "latency", "value": 20.0},
                        {"name": "latency", "value": 30.0},
                    ],
                },
            ]
        )
    )
    test = JsonTestConfig(name="test", file=str(sample), base_branch=None)
    selector = data_selector()
    selector.branch = "main"
    selector.metrics = ["throughput"]
    series = JsonImporter().fetch_data(test, selector=selector)
    assert series.time == [1712016000, 1712102400]
    assert series.data == {"throughput": [100.0, 110.0]}


def _write_json_runs(path, runs):
    import json

    path.write_text(
        json.dumps(
            [
                {
                    "timestamp": timestamp,
                    "attributes": {"branch": branch},
                    "metrics": [{"name": k, "value": v} for k, v in metrics.items()],
                }
                for timestamp, branch, metrics in runs
            ]
        )
    )
    return JsonTestConfig(name="test", file=str(path), base_branch=None)


def test_import_json_ignores_metrics_only_on_other_branch(tmp_path):
    test = _write_json_runs(
        tmp_path / "branches.json",
        [
            (1711929600, "main", {"throughput": 100.0}),
            (1712016000, "dev", {"throughput": 90.0, "latency": 10.0}),
            (1712102400, "main", {"throughput": 110.0}),
        ],
    )
    selector = data_selector()
    selector.branch = "main"
    series = JsonImporter().fetch_data(test, selector=selector)
    assert series.time == [1711929600, 1712102400]
    assert series.data == {"throughput": [100.0, 110.0]}


def test_import_json_ignores_metrics_removed_before_since(tmp_path):
    test = _write_json_runs(
        tmp_path / "removed.json",
        [
            (1711929600, "main", {"old_name": 1.0}),
            (1712016000, "main", {"throughput": 100.0}),
            (1712102400, "main", {"throughput": 110.0}),
        ],
    )
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 2, tzinfo=pytz.UTC)
    series = JsonImporter().fetch_data(test, selector=selector)
    assert series.data == {"throughput": [100.0, 110.0]}


def test_import_json_rejects_metric_added_within_selected_runs(tmp_path):
    test = _write_json_runs(
        tmp_path / "added.json",
        [
            (1711929600, "main", {"throughput": 100.0}),
            (1712016000, "main", {"throughput": 110.0, "latency": 10.0}),
        ],
    )
    with pytest.raises(DataImportError) as exc_info:
        JsonImporter().fetch_data(test, selector=data_selector())
    assert "missing metrics" in exc_info.value.message
    assert "latency" in exc_info.value.message
    assert "--metrics" in exc_info.value.message

    selector = data_selector()
    selector.metrics = ["throughput"]
    series = JsonImporter().fetch_data(test, selector=selector)
    assert series.data == {"throughput": [100.0, 110.0]}


def test_import_json_rejects_selected_metric_absent_from_branch(tmp_path):
    test = _write_json_runs(
        tmp_path / "selected_absent.json",
        [
            (1711929600, "main", {"throughput": 100.0}),
            (1712016000, "dev", {"latency": 10.0}),
        ],
    )
    selector = data_selector()
    selector.branch = "main"
    selector.metrics = ["latency"]
    with pytest.raises(DataImportError) as exc_info:
        JsonImporter().fetch_data(test, selector=selector)
    assert "missing metrics" in exc_info.value.message
    assert "latency" in exc_info.value.message


def test_import_json_without_attributes(tmp_path):
    import json

    sample = tmp_path / "no_attrs.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "timestamp": 1711929600,
                    "metrics": [{"name": "throughput", "value": 4821.0}],
                }
            ]
        )
    )
    test = JsonTestConfig(name="test", file=str(sample), base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 1, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert series.time == [1711929600]
    assert series.data["throughput"] == [4821.0]
    assert series.attributes == {}


def test_import_json_with_null_attributes(tmp_path):
    import json

    sample = tmp_path / "null_attrs.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "timestamp": 1711929600,
                    "attributes": None,
                    "metrics": [{"name": "throughput", "value": 4821.0}],
                }
            ]
        )
    )
    test = JsonTestConfig(name="test", file=str(sample), base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 1, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert series.time == [1711929600]
    assert series.data["throughput"] == [4821.0]
    assert series.attributes == {}


def test_import_json_mixed_attributes_and_branch_filter(tmp_path):
    import json

    sample = tmp_path / "mixed_attrs.json"
    sample.write_text(
        json.dumps(
            [
                {
                    "timestamp": 1711929600,
                    "attributes": {"branch": "main", "commit": "abc123"},
                    "metrics": [{"name": "throughput", "value": 100.0}],
                },
                {
                    "timestamp": 1712016000,
                    "metrics": [{"name": "throughput", "value": 110.0}],
                },
                {
                    "timestamp": 1712102400,
                    "attributes": None,
                    "metrics": [{"name": "throughput", "value": 120.0}],
                },
            ]
        )
    )
    test = JsonTestConfig(name="test", file=str(sample), base_branch=None)
    importer = JsonImporter()
    selector = data_selector()
    selector.since_time = datetime(2024, 4, 1, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert series.time == [1711929600, 1712016000, 1712102400]
    assert series.data["throughput"] == [100.0, 110.0, 120.0]
    assert series.attributes["branch"] == ["main", None, None]
    assert series.attributes["commit"] == ["abc123", None, None]


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"attributes": None},
        {"attributes": {"commit": "abc123"}},
        {"attributes": {"branch": None}},
    ],
    ids=["no-attributes", "null-attributes", "no-branch", "null-branch"],
)
@pytest.mark.parametrize("use_base_branch", [False, True])
def test_import_json_branch_filter_requires_branch_attribute(tmp_path, extra, use_base_branch):
    import json

    def result(timestamp, value, **fields):
        return {
            "timestamp": timestamp,
            "metrics": [{"name": "throughput", "value": value}],
            **fields,
        }

    sample = tmp_path / "missing_branch.json"
    sample.write_text(
        json.dumps(
            [
                result(1711929600, 100.0, **extra),
                result(1712016000, 110.0, attributes={"branch": "main"}),
                result(1712102400, 120.0, attributes={"branch": "dev"}),
            ]
        )
    )
    test = JsonTestConfig(
        name="my_benchmark", file=str(sample), base_branch="main" if use_base_branch else None
    )
    importer = JsonImporter()
    selector = data_selector()
    selector.branch = None if use_base_branch else "main"
    selector.since_time = datetime(2024, 4, 1, 0, 0, 0, tzinfo=pytz.UTC)
    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(test, selector=selector)
    assert "my_benchmark" in exc_info.value.message
    assert "'branch' attribute" in exc_info.value.message
    assert "2024-04-01" in exc_info.value.message

    # Results outside the selected time range don't need a branch
    selector.since_time = datetime(2024, 4, 2, 0, 0, 0, tzinfo=pytz.UTC)
    series = importer.fetch_data(test, selector=selector)
    assert series.time == [1712016000]
    assert series.data["throughput"] == [110.0]


@pytest.mark.parametrize(
    "importer,test",
    [
        (CsvImporter(), csv_test_config(SAMPLE_CSV)),
        (
            PostgresImporter(MockPostgres()),
            PostgresTestConfig(
                name="test",
                query="SELECT * FROM sample;",
                time_column="time",
                metrics=[PostgresMetric(m, 1, 1.0, m) for m in ("m1", "m2")],
                attributes=[],
            ),
        ),
        (
            BigQueryImporter(MockBigQuery()),
            BigQueryTestConfig(
                name="test",
                query="SELECT * FROM sample;",
                time_column="time",
                metrics=[BigQueryMetric(m, 1, 1.0, m) for m in ("m1", "m2")],
                attributes=[],
            ),
        ),
        (
            InfluxDBImporter(None),
            InfluxDBTestConfig(
                name="test",
                query="SELECT * FROM sample",
                time_column="time",
                metrics=[InfluxDBMetric(m, 1, 1.0, m) for m in ("m1", "m2")],
                attributes=[],
            ),
        ),
    ],
    ids=["csv", "postgres", "bigquery", "influxdb"],
)
def test_import_unknown_metrics(importer, test):
    selector = data_selector()
    selector.metrics = ["m1", "typo", "other"]
    with pytest.raises(DataImportError) as exc_info:
        importer.fetch_data(test, selector=selector)
    assert exc_info.value.message == (
        "Test test: metrics not found: typo, other. Available metrics: m1, m2"
    )
