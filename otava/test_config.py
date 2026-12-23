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

import os.path
from dataclasses import dataclass
from typing import Dict, List, Optional

from otava.csv_options import CsvConfig, CsvOptions


@dataclass
class TestConfig:
    name: str

    def fully_qualified_metric_names(self):
        raise NotImplementedError


@dataclass
class TestConfigError(Exception):
    message: str


@dataclass
class CsvMetric:
    name: str
    direction: int
    scale: float
    column: str


@dataclass
class CsvTestConfig(TestConfig):
    file: str
    csv_options: CsvOptions
    time_column: str
    metrics: Dict[str, CsvMetric]
    attributes: List[str]

    def __init__(
        self,
        name: str,
        file: str,
        csv_options: CsvOptions = CsvOptions(),
        time_column: str = "time",
        metrics: List[CsvMetric] = None,
        attributes: List[str] = None,
    ):
        self.name = name
        self.file = file
        self.csv_options = csv_options
        self.time_column = time_column
        self.metrics = {m.name: m for m in metrics} if metrics else {}
        self.attributes = attributes if attributes else {}

    def fully_qualified_metric_names(self) -> List[str]:
        return list(self.metrics.keys())


@dataclass
class GraphiteMetric:
    name: str
    direction: int
    scale: float
    suffix: str
    annotate: List[str]  # tags appended to Grafana annotations


@dataclass
class GraphiteTestConfig(TestConfig):
    prefix: str  # location of the performance data (use %{BRANCH} for branch substitution)
    metrics: Dict[str, GraphiteMetric]  # collection of metrics to fetch
    tags: List[str]  # tags to query graphite events for this test
    annotate: List[str]  # annotation tags

    def __init__(
        self,
        name: str,
        prefix: str,
        metrics: List[GraphiteMetric],
        tags: List[str],
        annotate: List[str],
    ):
        self.name = name
        self.prefix = prefix
        self.metrics = {m.name: m for m in metrics}
        self.tags = tags
        self.annotate = annotate

    def get_path(self, branch: Optional[str], metric_name: str) -> str:
        metric = self.metrics.get(metric_name)
        prefix = self.prefix
        if "%{BRANCH}" in prefix:
            if not branch:
                raise TestConfigError(
                    f"Test {self.name} uses %{{BRANCH}} in prefix but --branch was not specified"
                )
            prefix = prefix.replace("%{BRANCH}", branch)
        return prefix + "." + metric.suffix

    def fully_qualified_metric_names(self):
        return [f"{self.prefix}.{m.suffix}" for _, m in self.metrics.items()]


@dataclass
class HistoStatTestConfig(TestConfig):
    name: str
    file: str

    def fully_qualified_metric_names(self):
        from otava.importer import HistoStatImporter

        return HistoStatImporter().fetch_all_metric_names(self)


@dataclass
class PostgresMetric:
    name: str
    direction: int
    scale: float
    column: str


@dataclass
class PostgresTestConfig(TestConfig):
    query: str
    update_stmt: str
    time_column: str
    attributes: List[str]
    metrics: Dict[str, PostgresMetric]

    def __init__(
        self,
        name: str,
        query: str,
        update_stmt: str = "",
        time_column: str = "time",
        metrics: List[PostgresMetric] = None,
        attributes: List[str] = None,
    ):
        self.name = name
        self.query = query
        self.time_column = time_column
        self.metrics = {m.name: m for m in metrics} if metrics else {}
        self.attributes = attributes
        self.update_stmt = update_stmt

    def fully_qualified_metric_names(self) -> List[str]:
        return list(self.metrics.keys())


@dataclass
class BigQueryMetric:
    name: str
    direction: int
    scale: float
    column: str


@dataclass
class BigQueryTestConfig(TestConfig):
    query: str
    update_stmt: str
    time_column: str
    attributes: List[str]
    metrics: Dict[str, BigQueryMetric]

    def __init__(
        self,
        name: str,
        query: str,
        update_stmt: str = "",
        time_column: str = "time",
        metrics: List[BigQueryMetric] = None,
        attributes: List[str] = None,
    ):
        self.name = name
        self.query = query
        self.time_column = time_column
        self.metrics = {m.name: m for m in metrics} if metrics else {}
        self.attributes = attributes
        self.update_stmt = update_stmt

    def fully_qualified_metric_names(self) -> List[str]:
        return list(self.metrics.keys())


@dataclass
class InfluxDBMetric:
    name: str
    direction: int
    scale: float
    column: str


@dataclass
class InfluxDBTestConfig(TestConfig):
    query: str
    time_column: str
    attributes: List[str]
    metrics: Dict[str, InfluxDBMetric]
    query_language: str

    def __init__(
        self,
        name: str,
        query: str,
        time_column: str = "time",
        metrics: List[InfluxDBMetric] = None,
        attributes: List[str] = None,
        query_language: str = "sql",
    ):
        self.name = name
        self.query = query
        self.time_column = time_column
        self.metrics = {m.name: m for m in metrics} if metrics else {}
        self.attributes = attributes if attributes is not None else []
        self.query_language = query_language

    def fully_qualified_metric_names(self) -> List[str]:
        return list(self.metrics.keys())


def create_test_config(
    name: str, config: Dict, csv_config: Optional[CsvConfig] = None
) -> TestConfig:
    """
    Loads properties of a test from a dictionary read from otava's config file
    This dictionary must have the `type` property to determine the type of the test.
    Other properties depend on the type.
    Currently supported test types are `fallout`, `graphite`, `csv`, `json`, and `psql`.
    """
    # YAML reads a name such as 123 as a number
    metrics = config.get("metrics")
    if isinstance(metrics, Dict):
        config = {**config, "metrics": {str(k): v for k, v in metrics.items()}}
    elif isinstance(metrics, List):
        config = {**config, "metrics": [str(m) for m in metrics]}

    test_type = config.get("type")
    if test_type == "csv":
        return create_csv_test_config(name, config, csv_config)
    elif test_type == "graphite":
        return create_graphite_test_config(name, config)
    elif test_type == "histostat":
        return create_histostat_test_config(name, config)
    elif test_type == "postgres":
        return create_postgres_test_config(name, config)
    elif test_type == "bigquery":
        return create_bigquery_test_config(name, config)
    elif test_type == "influxdb":
        return create_influxdb_test_config(name, config)
    elif test_type == "json":
        return create_json_test_config(name, config)
    elif test_type is None:
        raise TestConfigError(f"Test type not set for test {name}")
    else:
        raise TestConfigError(f"Unknown test type {test_type} for test {name}")


def create_csv_test_config(
    test_name: str, test_info: Dict, csv_config: Optional[CsvConfig] = None
) -> CsvTestConfig:
    csv_options = CsvOptions()
    try:
        file = test_info["file"]
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {test_name}: {e.args[0]}")
    time_column = test_info.get("time_column", "time")
    metrics_info = test_info.get("metrics")
    metrics = []
    if isinstance(metrics_info, List):
        for name in metrics_info:
            metrics.append(CsvMetric(name, 1, 1.0, name))
    elif isinstance(metrics_info, Dict):
        for metric_name, metric_conf in metrics_info.items():
            metrics.append(
                CsvMetric(
                    name=metric_name,
                    column=metric_conf.get("column", metric_name),
                    direction=int(metric_conf.get("direction", "1")),
                    scale=float(metric_conf.get("scale", "1")),
                )
            )
    else:
        raise TestConfigError(f"Metrics of the test {test_name} must be a list or dictionary")

    attributes = test_info.get("attributes", [])
    if not isinstance(attributes, List):
        raise TestConfigError(f"Attributes of the test {test_name} must be a list")

    if test_info.get("csv_options"):
        per_test_options = test_info["csv_options"]
        csv_options.delimiter = per_test_options.get("delimiter", ",")
        csv_options.quote_char = per_test_options.get("quote_char", '"')
    if csv_config is not None:
        if csv_config.delimiter is not None:
            csv_options.delimiter = csv_config.delimiter
        if csv_config.quote_char is not None:
            csv_options.quote_char = csv_config.quote_char
    return CsvTestConfig(
        test_name,
        file,
        csv_options=csv_options,
        time_column=time_column,
        metrics=metrics,
        attributes=test_info.get("attributes"),
    )


def create_graphite_test_config(name: str, test_info: Dict) -> GraphiteTestConfig:
    try:
        metrics_info = test_info["metrics"]
        if not isinstance(metrics_info, Dict):
            raise TestConfigError(f"Test {name} metrics field is not a dictionary.")
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {name}: {e.args[0]}")

    metrics = []
    try:
        for metric_name, metric_conf in metrics_info.items():
            metrics.append(
                GraphiteMetric(
                    name=metric_name,
                    suffix=metric_conf["suffix"],
                    direction=int(metric_conf.get("direction", "1")),
                    scale=float(metric_conf.get("scale", "1")),
                    annotate=metric_conf.get("annotate", []),
                )
            )
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in {name}.metrics: {e.args[0]}")

    return GraphiteTestConfig(
        name,
        prefix=test_info["prefix"],
        tags=test_info.get("tags", []),
        annotate=test_info.get("annotate", []),
        metrics=metrics,
    )


def create_histostat_test_config(name: str, test_info: Dict) -> HistoStatTestConfig:
    try:
        file = test_info["file"]
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {name}: {e.args[0]}")
    if not os.path.exists(file):
        raise TestConfigError(
            f"Configuration referenced histostat file which does not exist: {file}"
        )
    return HistoStatTestConfig(name, file)


def create_postgres_test_config(test_name: str, test_info: Dict) -> PostgresTestConfig:
    try:
        time_column = test_info.get("time_column", "time")
        attributes = test_info.get("attributes", [])
        metrics_info = test_info.get("metrics")
        query = test_info["query"]
        update_stmt = test_info.get("update_statement", "")

        metrics = []
        if isinstance(metrics_info, List):
            for name in metrics_info:
                metrics.append(PostgresMetric(name, 1, 1.0, name))
        elif isinstance(metrics_info, Dict):
            for metric_name, metric_conf in metrics_info.items():
                metrics.append(
                    PostgresMetric(
                        name=metric_name,
                        column=metric_conf.get("column", metric_name),
                        direction=int(metric_conf.get("direction", "1")),
                        scale=float(metric_conf.get("scale", "1")),
                    )
                )
        else:
            raise TestConfigError(f"Metrics of the test {test_name} must be a list or dictionary")

        return PostgresTestConfig(test_name, query, update_stmt, time_column, metrics, attributes)
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {test_name}: {e.args[0]}")


def create_bigquery_test_config(test_name: str, test_info: Dict) -> BigQueryTestConfig:
    try:
        time_column = test_info.get("time_column", "time")
        attributes = test_info.get("attributes", [])
        metrics_info = test_info.get("metrics")
        query = test_info["query"]
        update_stmt = test_info.get("update_statement", "")

        metrics = []
        if isinstance(metrics_info, List):
            for name in metrics_info:
                metrics.append(BigQueryMetric(name, 1, 1.0, name))
        elif isinstance(metrics_info, Dict):
            for metric_name, metric_conf in metrics_info.items():
                metrics.append(
                    BigQueryMetric(
                        name=metric_name,
                        column=metric_conf.get("column", metric_name),
                        direction=int(metric_conf.get("direction", "1")),
                        scale=float(metric_conf.get("scale", "1")),
                    )
                )
        else:
            raise TestConfigError(f"Metrics of the test {test_name} must be a list or dictionary")

        return BigQueryTestConfig(test_name, query, update_stmt, time_column, metrics, attributes)
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {test_name}: {e.args[0]}")


def create_influxdb_test_config(test_name: str, test_info: Dict) -> InfluxDBTestConfig:
    try:
        query = test_info["query"]
        metrics_info = test_info["metrics"]
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {test_name}: {e.args[0]}")

    if not isinstance(metrics_info, (List, Dict)):
        raise TestConfigError(f"Metrics of the test {test_name} must be a list or dictionary")

    metrics = []
    if isinstance(metrics_info, List):
        metrics = [InfluxDBMetric(metric_name, 1, 1.0, metric_name) for metric_name in metrics_info]
    else:
        for metric_name, metric_conf in metrics_info.items():
            metrics.append(
                InfluxDBMetric(
                    name=metric_name,
                    column=metric_conf.get("column", metric_name),
                    direction=int(metric_conf.get("direction", "1")),
                    scale=float(metric_conf.get("scale", "1")),
                )
            )

    attributes = test_info.get("attributes", [])
    if not isinstance(attributes, List):
        raise TestConfigError(f"Attributes of the test {test_name} must be a list")
    query_language = test_info.get("query_language", "sql")
    if query_language not in ("sql", "influxql"):
        raise TestConfigError(
            f"Query language of the test {test_name} must be `sql` or `influxql`"
        )
    return InfluxDBTestConfig(
        test_name,
        query=query,
        time_column=test_info.get("time_column", "time"),
        metrics=metrics,
        attributes=attributes,
        query_language=query_language,
    )


@dataclass
class JsonMetric:
    name: str
    direction: int
    scale: float


@dataclass
class JsonTestConfig(TestConfig):
    name: str
    file: str
    base_branch: str
    # None means all metrics found in the file
    metrics: Optional[Dict[str, JsonMetric]] = None

    def fully_qualified_metric_names(self):
        from otava.importer import JsonImporter

        metric_names = JsonImporter().fetch_all_metric_names(self)
        return [f"{self.name}.{m}" for m in metric_names]


def create_json_test_config(name: str, test_info: Dict) -> JsonTestConfig:
    try:
        file = test_info["file"]
    except KeyError as e:
        raise TestConfigError(f"Configuration key not found in test {name}: {e.args[0]}")
    if not os.path.exists(file):
        raise TestConfigError(f"Configuration file not found: {file}")
    base_branch = test_info.get("base_branch", None)

    metrics_info = test_info.get("metrics")
    if metrics_info is None:
        metrics = None
    elif isinstance(metrics_info, List):
        metrics = {m: JsonMetric(m, 1, 1.0) for m in metrics_info}
    elif isinstance(metrics_info, Dict):
        metrics = {
            metric_name: JsonMetric(
                name=metric_name,
                direction=int(metric_conf.get("direction", "1")),
                scale=float(metric_conf.get("scale", "1")),
            )
            for metric_name, metric_conf in metrics_info.items()
        }
    else:
        raise TestConfigError(f"Metrics of the test {name} must be a list or dictionary")
    return JsonTestConfig(name, file, base_branch, metrics)
