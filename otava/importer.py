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

import csv
import json
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set

from otava._optional import MissingOptionalDependencyError
from otava.bigquery import BigQuery, _bigquery_module
from otava.config import Config
from otava.data_selector import DataSelector
from otava.graphite import DataPoint, Graphite, GraphiteError
from otava.influxdb import InfluxDB
from otava.postgres import Postgres
from otava.series import Metric, Series
from otava.test_config import (
    BigQueryTestConfig,
    CsvTestConfig,
    GraphiteTestConfig,
    HistoStatTestConfig,
    InfluxDBTestConfig,
    JsonTestConfig,
    PostgresTestConfig,
    TestConfig,
)
from otava.util import (
    DateFormatError,
    format_timestamp,
    merge_sorted,
    parse_datetime,
    resolution,
    round,
)


@dataclass
class DataImportError(IOError):
    message: str


def _select_metrics(test_conf: TestConfig, selected_metrics: Optional[List[str]]) -> Dict:
    """Returns the metrics defined in the test, limited to `selected_metrics` if given"""
    if selected_metrics is None:
        return test_conf.metrics
    unknown = [name for name in selected_metrics if name not in test_conf.metrics]
    if unknown:
        raise DataImportError(
            f"Test {test_conf.name}: metrics not found: {', '.join(unknown)}. "
            f"Available metrics: {', '.join(test_conf.metrics)}"
        )
    return {name: test_conf.metrics[name] for name in selected_metrics}


class Importer:
    """
    An Importer is responsible for importing performance metric data + metadata
    from some specified data source, and creating an appropriate PerformanceLog object
    from this imported data.
    """

    def fetch_data(self, test: TestConfig, selector: DataSelector = DataSelector()) -> Series:
        raise NotImplementedError

    def fetch_all_metric_names(self, test: TestConfig) -> List[str]:
        raise NotImplementedError


class GraphiteImporter(Importer):
    graphite: Graphite

    def __init__(self, graphite: Graphite):
        self.graphite = graphite

    def fetch_data(self, test: TestConfig, selector: DataSelector = DataSelector()) -> Series:
        """
        Loads test data from graphite.
        Converts raw timeseries data into a columnar format,
        where each metric is represented by a list of floats. All metrics
        have aligned indexes - that is values["foo"][3] applies to the
        the same time point as values["bar"][3]. The time points are extracted
        to a separate column.
        """
        if not isinstance(test, GraphiteTestConfig):
            raise ValueError("Expected GraphiteTestConfig")

        try:
            attributes = test.tags.copy()
            if selector.branch:
                attributes += [selector.branch]

            # if the user has specified since_<commit/version> and/or until_<commit/version>,
            # we need to attempt to extract a timestamp from appropriate Graphite events, and
            # update selector.since_time and selector.until_time, respectively
            since_events = self.graphite.fetch_events_with_matching_time_option(
                attributes, selector.since_commit, selector.since_version
            )
            if len(since_events) > 0:
                # since timestamps of metrics get rounded down, in order to include these, we need to
                # - round down the event's pub_time
                # - subtract a small amount of time (Graphite does not appear to include the left-hand
                # endpoint for a time range)
                rounded_time = round(
                    int(since_events[-1].pub_time.timestamp()),
                    resolution([int(since_events[-1].pub_time.timestamp())]),
                )
                selector.since_time = parse_datetime(str(rounded_time)) - timedelta(milliseconds=1)

            until_events = self.graphite.fetch_events_with_matching_time_option(
                attributes, selector.until_commit, selector.until_version
            )
            if len(until_events) > 0:
                selector.until_time = until_events[0].pub_time

            if selector.since_time.timestamp() > selector.until_time.timestamp():
                raise DataImportError(
                    f"Invalid time range: ["
                    f"{format_timestamp(int(selector.since_time.timestamp()))}, "
                    f"{format_timestamp(int(selector.until_time.timestamp()))}]"
                )

            metrics = test.metrics.values()
            if selector.metrics is not None:
                metrics = [m for m in metrics if m.name in selector.metrics]
            path_to_metric = {test.get_path(selector.branch, m.name): m for m in metrics}
            targets = [test.get_path(selector.branch, m.name) for m in metrics]

            graphite_result = self.graphite.fetch_data(targets, selector)
            if not graphite_result:
                raise DataImportError(f"No timeseries found in Graphite for test {test.name}.")

            times = [[x.time for x in series.points] for series in graphite_result]
            time: List[int] = merge_sorted(times)[-selector.last_n_points :]

            def column(series: List[DataPoint]) -> List[float]:
                value_by_time = dict([(x.time, x.value) for x in series])
                return [value_by_time.get(t) for t in time]

            # Keep order of the keys in the result values the same as order of metrics
            values = OrderedDict()
            for m in metrics:
                values[m.name] = []
            for ts in graphite_result:
                values[path_to_metric[ts.path].name] = column(ts.points)
            for m in metrics:
                if len(values[m.name]) == 0:
                    del values[m.name]
            metrics = [m for m in metrics if m.name in values.keys()]

            events = self.graphite.fetch_events(
                attributes, selector.since_time, selector.until_time
            )
            time_resolution = resolution(time)
            events_by_time = {}
            for e in events:
                events_by_time[round(int(e.pub_time.timestamp()), time_resolution)] = e

            run_ids = []
            commits = []
            versions = []
            branches = []
            for t in time:
                event = events_by_time.get(t)
                run_ids.append(event.run_id if event is not None else None)
                commits.append(event.commit if event is not None else None)
                versions.append(event.version if event is not None else None)
                branches.append(event.branch if event is not None else None)

            attributes = {
                "run": run_ids,
                "branch": branches,
                "version": versions,
                "commit": commits,
            }
            if selector.attributes is not None:
                attributes = {a: attributes[a] for a in selector.attributes}

            metrics = {m.name: Metric(m.direction, m.scale) for m in metrics}
            return Series(
                test.name,
                branch=selector.branch,
                time=time,
                metrics=metrics,
                data=values,
                attributes=attributes,
            )

        except GraphiteError as e:
            raise DataImportError(f"Failed to import test {test.name}: {e.message}")

    def fetch_all_metric_names(self, test_conf: GraphiteTestConfig) -> List[str]:
        return [m for m in test_conf.metrics.keys()]


class CsvImporter(Importer):
    @staticmethod
    def check_row_len(headers, row):
        if len(row) < len(headers):
            raise DataImportError(
                "Number of values in the row does not match "
                "number of columns in the table header: " + str(row)
            )

    @staticmethod
    def check_has_column(column: str, headers: List[str]):
        if column not in headers:
            raise DataImportError("Column not found: " + column)

    BRANCH_COLUMN = "branch"

    def fetch_data(self, test_conf: TestConfig, selector: DataSelector = DataSelector()) -> Series:

        if not isinstance(test_conf, CsvTestConfig):
            raise ValueError("Expected CsvTestConfig")

        since_time = selector.since_time
        until_time = selector.until_time
        file = Path(test_conf.file)

        if since_time.timestamp() > until_time.timestamp():
            raise DataImportError(
                f"Invalid time range: ["
                f"{format_timestamp(int(since_time.timestamp()))}, "
                f"{format_timestamp(int(until_time.timestamp()))}]"
            )

        try:
            with open(file, newline="") as csv_file:
                reader = csv.reader(
                    csv_file,
                    delimiter=test_conf.csv_options.delimiter,
                    quotechar=test_conf.csv_options.quote_char,
                )

                headers: List[str] = next(reader, None)
                metrics = _select_metrics(test_conf, selector.metrics)

                # Check for branch column
                has_branch_column = self.BRANCH_COLUMN in headers
                branch_index = headers.index(self.BRANCH_COLUMN) if has_branch_column else None

                if selector.branch and not has_branch_column:
                    # --branch specified but no branch column
                    raise DataImportError(
                        f"Test {test_conf.name}: --branch was specified but CSV file does not have "
                        f"a '{self.BRANCH_COLUMN}' column. Add a branch column to the CSV file."
                    )

                # Decide which columns to fetch into which components of the result:
                try:
                    time_index: int = headers.index(test_conf.time_column)
                    attr_indexes: List[int] = [headers.index(c) for c in test_conf.attributes]
                    metric_names = [m.name for m in metrics.values()]
                    metric_columns = [m.column for m in metrics.values()]
                    metric_indexes: List[int] = [headers.index(c) for c in metric_columns]
                except ValueError as err:
                    raise DataImportError(f"Column not found {err.args[0]}")

                if time_index in attr_indexes:
                    attr_indexes.remove(time_index)
                if time_index in metric_indexes:
                    metric_indexes.remove(time_index)

                # Initialize empty lists to store the data and metadata:
                # Keep the parsed datetimes (not just whole seconds) so rows
                # can be sorted below at sub-second precision; the integer
                # timestamps handed to Series are derived from them.
                timestamps: List[datetime] = []
                data: Dict[str, List[float]] = {}
                for n in metric_names:
                    data[n] = []
                attributes: Dict[str, List[str]] = {}
                for i in attr_indexes:
                    attributes[headers[i]] = []

                branches: Set[str] = set()

                # Append the lists with data from each row:
                for row in reader:
                    self.check_row_len(headers, row)

                    # Track branch values if branch column exists
                    if has_branch_column:
                        row_branch = row[branch_index]
                        branches.add(row_branch)
                        # Filter by branch if --branch is specified
                        if selector.branch and row_branch != selector.branch:
                            continue

                    # Filter by time:
                    ts: datetime = self.__convert_time(row[time_index])
                    if since_time is not None and ts < since_time:
                        continue
                    if until_time is not None and ts >= until_time:
                        continue
                    timestamps.append(ts)

                    # Read metric values. Note we can still fail on conversion to float,
                    # because the user is free to override the column selection and thus
                    # they may select a column that contains non-numeric data:
                    for name, i in zip(metric_names, metric_indexes):
                        try:
                            data[name].append(float(row[i]))
                        except ValueError as err:
                            raise DataImportError(
                                "Could not convert value in column "
                                + headers[i]
                                + ": "
                                + err.args[0]
                            )

                    # Attributes are just copied as-is, with no conversion:
                    for i in attr_indexes:
                        attributes[headers[i]].append(row[i])

                # Branch column exists but --branch not specified and multiple branches found
                if has_branch_column and not selector.branch and len(branches) > 1:
                    raise DataImportError(
                        f"Test {test_conf.name}: CSV file contains data from multiple branches. "
                        f"Analyzing results across different branches will produce confusing results. "
                        f"Use --branch to select a specific branch.\n"
                        f"Branches found:\n" + "\n".join(sorted(branches))
                    )

                # Convert metrics to series.Metrics
                metrics = {m.name: Metric(m.direction, m.scale) for m in metrics.values()}

                # Every column must hold exactly one value per row before
                # the rows are permuted below. A column configured twice
                # (e.g. attributes=["commit", "commit"]) collects two values
                # per row, and permuting it by row index would silently
                # drop the extra values and misalign the rest, so reject it
                # here instead of letting it reach Series.
                for columns in (data, attributes):
                    for name, column in columns.items():
                        if len(column) != len(timestamps):
                            raise DataImportError(
                                f"Test {test_conf.name}: column '{name}' has "
                                f"{len(column)} values for {len(timestamps)} rows. "
                                f"Check that it is not configured more than once."
                            )

                # Rows are not guaranteed to be in chronological order (e.g. a
                # newest-first export). Sort by time, keeping every column
                # aligned, so the analysis sees the series in time order and
                # --last below keeps the most recent points rather than the
                # last rows of the file. Sort by the parsed datetimes rather
                # than whole seconds, so rows within the same second are
                # ordered by their actual (sub-second) time; the sort is
                # stable, so rows sharing a timestamp keep their file order.
                # parse_datetime always returns timezone-aware datetimes, so
                # ordering them agrees with ordering their timestamps, and
                # the integer seconds in `time` are unchanged.
                order = sorted(range(len(timestamps)), key=lambda i: timestamps[i])
                time = [int(timestamps[i].timestamp()) for i in order]
                if order != list(range(len(timestamps))):
                    data = {k: [v[i] for i in order] for k, v in data.items()}
                    attributes = {k: [v[i] for i in order] for k, v in attributes.items()}

                # Leave last n points:
                time = time[-selector.last_n_points :]
                tmp = data
                data = {}
                for k, v in tmp.items():
                    data[k] = v[-selector.last_n_points :]
                tmp = attributes
                attributes = {}
                for k, v in tmp.items():
                    attributes[k] = v[-selector.last_n_points :]

                return Series(
                    test_conf.name,
                    branch=selector.branch,
                    time=time,
                    metrics=metrics,
                    data=data,
                    attributes=attributes,
                )

        except FileNotFoundError:
            raise DataImportError(f"Input file not found: {file}")

    @staticmethod
    def __convert_time(time: str):
        try:
            return parse_datetime(time)
        except DateFormatError as err:
            raise DataImportError(err.message)

    def fetch_all_metric_names(self, test_conf: CsvTestConfig) -> List[str]:
        return [m for m in test_conf.metrics.keys()]


class HistoStatImporter(Importer):

    __TAG_METRICS = {
        "count": {"direction": 1, "scale": "1", "col": 3},
        "min": {"direction": -1, "scale": "1.0e-6", "col": 4},
        "p25": {"direction": -1, "scale": "1.0e-6", "col": 5},
        "p50": {"direction": -1, "scale": "1.0e-6", "col": 6},
        "p75": {"direction": -1, "scale": "1.0e-6", "col": 7},
        "p90": {"direction": -1, "scale": "1.0e-6", "col": 8},
        "p95": {"direction": -1, "scale": "1.0e-6", "col": 9},
        "p98": {"direction": -1, "scale": "1.0e-6", "col": 10},
        "p99": {"direction": -1, "scale": "1.0e-6", "col": 11},
        "p999": {"direction": -1, "scale": "1.0e-6", "col": 12},
        "p9999": {"direction": -1, "scale": "1.0e-6", "col": 13},
        "max": {"direction": -1, "scale": "1.0e-6", "col": 14},
    }

    @contextmanager
    def __csv_reader(self, test: HistoStatTestConfig):
        with open(Path(test.file), newline="") as csv_file:
            yield csv.reader(csv_file)

    @staticmethod
    def __parse_tag(tag: str):
        return tag.split("=")[1]

    def __get_tags(self, test: HistoStatTestConfig) -> List[str]:
        tags = set()
        with self.__csv_reader(test) as reader:
            for row in reader:
                if row[0].startswith("#"):
                    continue
                tag = self.__parse_tag(row[0])
                if tag in tags:
                    break
                tags.add(tag)
        return list(tags)

    @staticmethod
    def __metric_from_components(tag, tag_metric):
        return f"{tag}.{tag_metric}"

    def fetch_data(
        self, test: HistoStatTestConfig, selector: DataSelector = DataSelector()
    ) -> Series:
        def selected(metric_name):
            return metric_name in selector.metrics if selector.metrics is not None else True

        since = selector.since_time.timestamp()
        until = selector.until_time.timestamp()
        if since > until:
            raise DataImportError(
                "Invalid time range: "
                f"[{format_timestamp(int(since))}, {format_timestamp(int(until))}]"
            )

        metrics = {}
        tag_count = 0
        for tag in self.__get_tags(test):
            tag_count += 1
            for tag_metric, attrs in self.__TAG_METRICS.items():
                if selected(self.__metric_from_components(tag, tag_metric)):
                    metrics[self.__metric_from_components(tag, tag_metric)] = Metric(
                        attrs["direction"], attrs["scale"]
                    )

        data = {k: [] for k in metrics.keys()}
        time = []
        with self.__csv_reader(test) as reader:
            start_time = None
            for row in reader:
                if not row[0].startswith("#"):
                    break
                if "StartTime" in row[0]:
                    parts = row[0].split(" ")
                    start_time = datetime.fromtimestamp(float(parts[1]), tz=timezone.utc)

            if start_time is None:
                raise DataImportError("No Start Time specified in HistoStat CSV comment")

            # Last iteration of row is the first non-comment row. Parse it now.
            tag_interval = 0
            include_interval = False
            while row:
                if tag_interval % tag_count == 0:
                    # Introduces a slight inaccuracy - each tag can report its interval start time
                    # with some millisecond difference. Choosing a single tag interval allows us
                    # to maintain the 'indexed by a single time variable' contract required by
                    # Series, but the time reported for almost all metrics will be _slightly_ off.
                    interval_start = start_time + timedelta(seconds=float(row[1]))
                    timestamp = interval_start.timestamp()
                    include_interval = since <= timestamp < until
                    if include_interval:
                        time.append(int(timestamp))
                tag_interval += 1
                if include_interval:
                    tag = self.__parse_tag(row[0])
                    for tag_metric, attrs in self.__TAG_METRICS.items():
                        metric_name = self.__metric_from_components(tag, tag_metric)
                        if selected(metric_name):
                            data[metric_name].append(float(row[attrs["col"]]))
                try:
                    row = next(reader)
                except StopIteration:
                    row = None

        # Leave last n points:
        time = time[-selector.last_n_points :]
        tmp = data
        data = {}
        for k, v in tmp.items():
            data[k] = v[-selector.last_n_points :]

        return Series(test.name, None, time, metrics, data, dict())

    def fetch_all_metric_names(self, test: HistoStatTestConfig) -> List[str]:
        metric_names = []
        for tag in self.__get_tags(test):
            for tag_metric in self.__TAG_METRICS.keys():
                metric_names.append(self.__metric_from_components(tag, tag_metric))
        return metric_names


class PostgresImporter(Importer):
    __postgres: Postgres

    def __init__(self, postgres: Postgres):
        self.__postgres = postgres

    def fetch_data(self, test_conf: TestConfig, selector: DataSelector = DataSelector()) -> Series:
        if not isinstance(test_conf, PostgresTestConfig):
            raise ValueError("Expected PostgresTestConfig")

        since_time = selector.since_time
        until_time = selector.until_time
        if since_time.timestamp() > until_time.timestamp():
            raise DataImportError(
                f"Invalid time range: ["
                f"{format_timestamp(int(since_time.timestamp()))}, "
                f"{format_timestamp(int(until_time.timestamp()))}]"
            )
        metrics = _select_metrics(test_conf, selector.metrics)

        # Handle %{BRANCH} placeholder using parameterized query to prevent SQL injection
        query = test_conf.query
        params = None
        if "%{BRANCH}" in query:
            if not selector.branch:
                raise DataImportError(
                    f"Test {test_conf.name} uses %{{BRANCH}} in query but --branch was not specified"
                )
            # Count occurrences and create matching number of parameters
            placeholder_count = query.count("%{BRANCH}")
            # Replace placeholder with %s for pg8000 parameterized query
            query = query.replace("%{BRANCH}", "%s")
            params = tuple(selector.branch for _ in range(placeholder_count))

        columns, rows = self.__postgres.fetch_data(query, params)

        # Decide which columns to fetch into which components of the result:
        try:
            time_index: int = columns.index(test_conf.time_column)
            attr_indexes: List[int] = [columns.index(c) for c in test_conf.attributes]
            metric_names = [m.name for m in metrics.values()]
            metric_columns = [m.column for m in metrics.values()]
            metric_indexes: List[int] = [columns.index(c) for c in metric_columns]
        except ValueError as err:
            raise DataImportError(f"Column not found {err.args[0]}")

        time: List[float] = []
        data: Dict[str, List[float]] = {}
        for n in metric_names:
            data[n] = []
        attributes: Dict[str, List[str]] = {}
        for i in attr_indexes:
            attributes[columns[i]] = []

        for row in rows:
            ts: datetime = row[time_index]
            if since_time is not None and ts < since_time:
                continue
            if until_time is not None and ts >= until_time:
                continue
            time.append(ts.timestamp())

            # Read metric values. Note we can still fail on conversion to float,
            # because the user is free to override the column selection and thus
            # they may select a column that contains non-numeric data:
            for name, i in zip(metric_names, metric_indexes):
                try:
                    data[name].append(float(row[i]))
                except ValueError as err:
                    raise DataImportError(
                        "Could not convert value in column " + columns[i] + ": " + err.args[0]
                    )

            # Attributes are just copied as-is, with no conversion:
            for i in attr_indexes:
                attributes[columns[i]].append(row[i])

        # Convert metrics to series.Metrics
        metrics = {m.name: Metric(m.direction, m.scale) for m in metrics.values()}

        # Leave last n points:
        time = time[-selector.last_n_points :]
        tmp = data
        data = {}
        for k, v in tmp.items():
            data[k] = v[-selector.last_n_points :]
        tmp = attributes
        attributes = {}
        for k, v in tmp.items():
            attributes[k] = v[-selector.last_n_points :]

        return Series(
            test_conf.name,
            branch=selector.branch,
            time=time,
            metrics=metrics,
            data=data,
            attributes=attributes,
        )

    def fetch_all_metric_names(self, test_conf: PostgresTestConfig) -> List[str]:
        return [m for m in test_conf.metrics.keys()]


class JsonImporter(Importer):
    def __init__(self):
        self._data = {}

    @staticmethod
    def _read_json_file(filename: str):
        try:
            return json.load(open(filename))
        except FileNotFoundError:
            raise DataImportError(f"Input file not found: {filename}")

    def inputfile(self, test_conf: JsonTestConfig):
        if test_conf.file not in self._data:
            self._data[test_conf.file] = self._read_json_file(test_conf.file)
        return self._data[test_conf.file]

    def fetch_data(self, test_conf: TestConfig, selector: DataSelector = DataSelector()) -> Series:

        if not isinstance(test_conf, JsonTestConfig):
            raise ValueError("Expected JsonTestConfig")

        # TODO: refactor. THis is copy pasted from CSV importer
        since_time = selector.since_time
        until_time = selector.until_time

        if since_time.timestamp() > until_time.timestamp():
            raise DataImportError(
                f"Invalid time range: ["
                f"{format_timestamp(int(since_time.timestamp()))}, "
                f"{format_timestamp(int(until_time.timestamp()))}]"
            )

        time = []
        data = OrderedDict()
        metrics = OrderedDict()
        attributes = OrderedDict()

        for name in self.fetch_all_metric_names(test_conf):
            # Ignore metrics if selector.metrics is not None and name is not in selector.metrics
            if selector.metrics is not None and name not in selector.metrics:
                continue
            data[name] = []

        attr_names = self.fetch_all_attribute_names(test_conf)
        for name in attr_names:
            attributes[name] = []

        # If the user specified a branch, only include results from that branch.
        # Otherwise if the test config specifies a branch, only include results from that branch.
        # Else include all results.
        branch = None
        if selector.branch:
            branch = selector.branch
        elif test_conf.base_branch:
            branch = test_conf.base_branch

        objs = self.inputfile(test_conf)
        list_of_json_obj = []
        for o in objs:
            ts = o["timestamp"]
            if since_time is not None and ts < since_time.timestamp():
                continue
            if until_time is not None and ts >= until_time.timestamp():
                continue
            if branch:
                result_branch = (o.get("attributes") or {}).get("branch")
                if result_branch is None:
                    raise DataImportError(
                        f"Test {test_conf.name}: cannot filter by branch '{branch}' because the "
                        f"result at {format_timestamp(int(ts))} in {test_conf.file} does not have "
                        f"a 'branch' attribute."
                    )
                if result_branch != branch:
                    continue
            list_of_json_obj.append(o)

        for result in list_of_json_obj:
            time.append(result["timestamp"])
            for metric in result["metrics"]:
                # Skip metrics not in selector.metrics if selector.metrics is enabled
                if metric["name"] not in data:
                    continue

                data[metric["name"]].append(metric["value"])
                metrics[metric["name"]] = Metric(1, 1.0)
        for a in attr_names:
            attributes[a] = [(o.get("attributes") or {}).get(a) for o in list_of_json_obj]

        # Leave last n points:
        time = time[-selector.last_n_points :]
        tmp = data
        data = {}
        for k, v in tmp.items():
            data[k] = v[-selector.last_n_points :]
        tmp = attributes
        attributes = {}
        for k, v in tmp.items():
            attributes[k] = v[-selector.last_n_points :]

        return Series(
            test_conf.name,
            branch=None,
            time=time,
            metrics=metrics,
            data=data,
            attributes=attributes,
        )

    def fetch_all_metric_names(self, test_conf: JsonTestConfig) -> List[str]:
        metric_names = set()
        list_of_json_obj = self.inputfile(test_conf)
        for result in list_of_json_obj:
            for metric in result["metrics"]:
                metric_names.add(metric["name"])
        return [m for m in metric_names]

    def fetch_all_attribute_names(self, test_conf: JsonTestConfig) -> List[str]:
        attr_names = set()
        list_of_json_obj = self.inputfile(test_conf)
        for result in list_of_json_obj:
            for a in result.get("attributes") or {}:
                attr_names.add(a)
        return [m for m in attr_names]


class BigQueryImporter(Importer):
    __bigquery: BigQuery

    def __init__(self, bigquery: BigQuery):
        self.__bigquery = bigquery

    def fetch_data(
        self, test_conf: BigQueryTestConfig, selector: DataSelector = DataSelector()
    ) -> Series:
        if not isinstance(test_conf, BigQueryTestConfig):
            raise ValueError("Expected BigQueryTestConfig")

        since_time = selector.since_time
        until_time = selector.until_time
        if since_time.timestamp() > until_time.timestamp():
            raise DataImportError(
                f"Invalid time range: ["
                f"{format_timestamp(int(since_time.timestamp()))}, "
                f"{format_timestamp(int(until_time.timestamp()))}]"
            )
        metrics = _select_metrics(test_conf, selector.metrics)

        # Handle %{BRANCH} placeholder using parameterized query to prevent SQL injection
        query = test_conf.query
        params = None
        if "%{BRANCH}" in query:
            if not selector.branch:
                raise DataImportError(
                    f"Test {test_conf.name} uses %{{BRANCH}} in query but --branch was not specified"
                )
            # Replace placeholder with @branch for BigQuery parameterized query
            query = query.replace("%{BRANCH}", "@branch")
            params = [
                _bigquery_module().ScalarQueryParameter("branch", "STRING", selector.branch)
            ]

        columns, rows = self.__bigquery.fetch_data(query, params)

        # Decide which columns to fetch into which components of the result:
        try:
            time_index: int = columns.index(test_conf.time_column)
            attr_indexes: List[int] = [columns.index(c) for c in test_conf.attributes]
            metric_names = [m.name for m in metrics.values()]
            metric_columns = [m.column for m in metrics.values()]
            metric_indexes: List[int] = [columns.index(c) for c in metric_columns]
        except ValueError as err:
            raise DataImportError(f"Column not found {err.args[0]}")

        time: List[float] = []
        data: Dict[str, List[float]] = {}
        for n in metric_names:
            data[n] = []
        attributes: Dict[str, List[str]] = {}
        for i in attr_indexes:
            attributes[columns[i]] = []

        for row in rows:
            ts: datetime = row[time_index]
            if since_time is not None and ts < since_time:
                continue
            if until_time is not None and ts >= until_time:
                continue
            time.append(ts.timestamp())

            # Read metric values. Note we can still fail on conversion to float,
            # because the user is free to override the column selection and thus
            # they may select a column that contains non-numeric data:
            for name, i in zip(metric_names, metric_indexes):
                try:
                    data[name].append(float(row[i]))
                except ValueError as err:
                    raise DataImportError(
                        "Could not convert value in column " + columns[i] + ": " + err.args[0]
                    )

            # Attributes are just copied as-is, with no conversion:
            for i in attr_indexes:
                attributes[columns[i]].append(row[i])

        # Convert metrics to series.Metrics
        metrics = {m.name: Metric(m.direction, m.scale) for m in metrics.values()}

        # Leave last n points:
        time = time[-selector.last_n_points :]
        tmp = data
        data = {}
        for k, v in tmp.items():
            data[k] = v[-selector.last_n_points :]
        tmp = attributes
        attributes = {}
        for k, v in tmp.items():
            attributes[k] = v[-selector.last_n_points :]

        return Series(
            test_conf.name,
            branch=selector.branch,
            time=time,
            metrics=metrics,
            data=data,
            attributes=attributes,
        )

    def fetch_all_metric_names(self, test_conf: BigQueryTestConfig) -> List[str]:
        return [m for m in test_conf.metrics.keys()]


class InfluxDBImporter(Importer):
    def __init__(self, influxdb: InfluxDB):
        self.__influxdb = influxdb

    def fetch_data(self, test_conf: TestConfig, selector: DataSelector = DataSelector()) -> Series:
        if not isinstance(test_conf, InfluxDBTestConfig):
            raise ValueError("Expected InfluxDBTestConfig")

        since_time = selector.since_time
        until_time = selector.until_time
        if since_time.timestamp() > until_time.timestamp():
            raise DataImportError(
                f"Invalid time range: [{format_timestamp(int(since_time.timestamp()))}, "
                f"{format_timestamp(int(until_time.timestamp()))}]"
            )

        metrics = _select_metrics(test_conf, selector.metrics)
        query = test_conf.query
        if "%{BRANCH}" in query:
            if not selector.branch:
                raise DataImportError(
                    f"Test {test_conf.name} uses %{{BRANCH}} in query but --branch was not specified"
                )
            if test_conf.query_language == "influxql":
                escaped_branch = (
                    selector.branch.replace("\\", "\\\\")
                    .replace("'", "\\'")
                    .replace("\r", "\\r")
                    .replace("\n", "\\n")
                )
            else:
                escaped_branch = selector.branch.replace("'", "''")
            branch_literal = f"'{escaped_branch}'"
            query = query.replace("%{BRANCH}", branch_literal)

        try:
            columns, rows = self.__influxdb.fetch_data(query, test_conf.query_language)
        except MissingOptionalDependencyError:
            raise
        except Exception as err:
            raise DataImportError(f"Failed to import test {test_conf.name}: {err}") from err

        required_columns = [
            test_conf.time_column,
            *test_conf.attributes,
            *(metric.column for metric in metrics.values()),
        ]
        for column in required_columns:
            if column not in columns:
                raise DataImportError(f"Column not found {column!r} is not in list")

        time_index = columns.index(test_conf.time_column)
        attr_indexes = [columns.index(column) for column in test_conf.attributes]
        metric_names = [metric.name for metric in metrics.values()]
        metric_indexes = [columns.index(metric.column) for metric in metrics.values()]

        time = []
        data = {name: [] for name in metric_names}
        attributes = {columns[index]: [] for index in attr_indexes}
        for row in rows:
            timestamp = row[time_index]
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            if timestamp < since_time or timestamp >= until_time:
                continue
            time.append(timestamp.timestamp())
            for name, index in zip(metric_names, metric_indexes):
                try:
                    data[name].append(float(row[index]))
                except (TypeError, ValueError) as err:
                    raise DataImportError(
                        f"Could not convert value in column {columns[index]}: {err}"
                    )
            for index in attr_indexes:
                attributes[columns[index]].append(row[index])

        metrics = {metric.name: Metric(metric.direction, metric.scale) for metric in metrics.values()}
        time = time[-selector.last_n_points :]
        data = {name: values[-selector.last_n_points :] for name, values in data.items()}
        attributes = {
            name: values[-selector.last_n_points :] for name, values in attributes.items()
        }
        return Series(
            test_conf.name,
            branch=selector.branch,
            time=time,
            metrics=metrics,
            data=data,
            attributes=attributes,
        )

    def fetch_all_metric_names(self, test_conf: InfluxDBTestConfig) -> List[str]:
        return list(test_conf.metrics.keys())


class Importers:
    __config: Config
    __csv_importer: Optional[CsvImporter]
    __graphite_importer: Optional[GraphiteImporter]
    __histostat_importer: Optional[HistoStatImporter]
    __postgres_importer: Optional[PostgresImporter]
    __json_importer: Optional[JsonImporter]
    __bigquery_importer: Optional[BigQueryImporter]
    __influxdb_importer: Optional[InfluxDBImporter]

    def __init__(self, config: Config):
        self.__config = config
        self.__csv_importer = None
        self.__graphite_importer = None
        self.__histostat_importer = None
        self.__postgres_importer = None
        self.__json_importer = None
        self.__bigquery_importer = None
        self.__influxdb_importer = None

    def csv_importer(self) -> CsvImporter:
        if self.__csv_importer is None:
            self.__csv_importer = CsvImporter()
        return self.__csv_importer

    def graphite_importer(self) -> GraphiteImporter:
        if self.__graphite_importer is None:
            self.__graphite_importer = GraphiteImporter(Graphite(self.__config.graphite))
        return self.__graphite_importer

    def histostat_importer(self) -> HistoStatImporter:
        if self.__histostat_importer is None:
            self.__histostat_importer = HistoStatImporter()
        return self.__histostat_importer

    def postgres_importer(self) -> PostgresImporter:
        if self.__postgres_importer is None:
            self.__postgres_importer = PostgresImporter(Postgres(self.__config.postgres))
        return self.__postgres_importer

    def json_importer(self) -> JsonImporter:
        if self.__json_importer is None:
            self.__json_importer = JsonImporter()
        return self.__json_importer

    def bigquery_importer(self) -> BigQueryImporter:
        if self.__bigquery_importer is None:
            self.__bigquery_importer = BigQueryImporter(BigQuery(self.__config.bigquery))
        return self.__bigquery_importer

    def influxdb_importer(self) -> InfluxDBImporter:
        if self.__influxdb_importer is None:
            self.__influxdb_importer = InfluxDBImporter(InfluxDB(self.__config.influxdb))
        return self.__influxdb_importer

    def get(self, test: TestConfig) -> Importer:
        if isinstance(test, CsvTestConfig):
            return self.csv_importer()
        elif isinstance(test, GraphiteTestConfig):
            return self.graphite_importer()
        elif isinstance(test, HistoStatTestConfig):
            return self.histostat_importer()
        elif isinstance(test, PostgresTestConfig):
            return self.postgres_importer()
        elif isinstance(test, JsonTestConfig):
            return self.json_importer()
        elif isinstance(test, BigQueryTestConfig):
            return self.bigquery_importer()
        elif isinstance(test, InfluxDBTestConfig):
            return self.influxdb_importer()
        else:
            raise ValueError(f"Unsupported test type {type(test)}")
