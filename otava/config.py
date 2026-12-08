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
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import configargparse
from ruamel.yaml import YAML

from otava.bigquery import BigQueryConfig
from otava.csv_options import CsvConfig
from otava.grafana import GrafanaConfig
from otava.graphite import GraphiteConfig
from otava.influxdb import InfluxDBConfig
from otava.postgres import PostgresConfig
from otava.slack import SlackConfig
from otava.test_config import TestConfig, create_test_config


@dataclass
class Config:
    csv: CsvConfig
    graphite: Optional[GraphiteConfig]
    grafana: Optional[GrafanaConfig]
    tests: Dict[str, TestConfig]
    test_groups: Dict[str, List[TestConfig]]
    slack: SlackConfig
    postgres: PostgresConfig
    bigquery: BigQueryConfig
    influxdb: InfluxDBConfig


@dataclass
class ConfigError(Exception):
    message: str


def load_tests(config: Dict, csv_config: Optional[CsvConfig] = None) -> Dict[str, TestConfig]:
    tests = config.get("tests", {})
    if not isinstance(tests, Dict):
        raise ConfigError("Property `tests` is not a dictionary")

    result = {}
    for test_name, test_config in tests.items():
        if "inherit" in test_config:
            raise ConfigError(
                f"Test {test_name} uses the removed `inherit` property. "
                "Use YAML anchors and merge keys instead: define the shared configuration "
                "under an anchor and reference it with `<<: *anchor`."
            )
        result[test_name] = create_test_config(test_name, test_config, csv_config)

    return result


def load_test_groups(config: Dict, tests: Dict[str, TestConfig]) -> Dict[str, List[TestConfig]]:
    groups = config.get("test_groups", {})
    if not isinstance(groups, Dict):
        raise ConfigError("Property `test_groups` is not a dictionary")

    result = {}
    for group_name, test_names in groups.items():
        test_list = []
        if not isinstance(test_names, List):
            raise ConfigError(f"Test group {group_name} must be a list")
        for test_name in test_names:
            test_config = tests.get(test_name)
            if test_config is None:
                raise ConfigError(f"Test {test_name} referenced by group {group_name} not found.")
            test_list.append(test_config)

        result[group_name] = test_list

    return result


def load_config_from_parser_args(args: configargparse.Namespace) -> Config:
    csv_config = CsvConfig.from_parser_args(args)
    config_file = getattr(args, "config_file", None)
    if config_file is not None:
        yaml = YAML(typ="safe")
        config = yaml.load(Path(config_file).read_text())

        tests = load_tests(config, csv_config)
        groups = load_test_groups(config, tests)
    else:
        logging.warning("Otava configuration file not found or not specified")
        tests = {}
        groups = {}

    return Config(
        csv=csv_config,
        graphite=GraphiteConfig.from_parser_args(args),
        grafana=GrafanaConfig.from_parser_args(args),
        slack=SlackConfig.from_parser_args(args),
        postgres=PostgresConfig.from_parser_args(args),
        bigquery=BigQueryConfig.from_parser_args(args),
        influxdb=InfluxDBConfig.from_parser_args(args),
        tests=tests,
        test_groups=groups,
    )


class NestedYAMLConfigFileParser(configargparse.ConfigFileParser):
    """
    Custom YAML config file parser that supports nested YAML structures.
    Maps nested keys like 'slack: {token: value}' to 'slack-token=value', i.e. CLI argument style.
    Recasts values from YAML inferred types to strings as expected for CLI arguments.
    """

    CLI_CONFIG_SECTIONS = [
        CsvConfig.NAME,
        GraphiteConfig.NAME,
        GrafanaConfig.NAME,
        SlackConfig.NAME,
        PostgresConfig.NAME,
        BigQueryConfig.NAME,
        InfluxDBConfig.NAME,
    ]

    TOP_LEVEL_CLI_KEYS = ["branch"]

    def parse(self, stream):
        yaml = YAML(typ="safe")
        config_data = yaml.load(stream)
        if config_data is None:
            return {}

        flattened_dict = {}
        for key, value in config_data.items():
            if key in self.CLI_CONFIG_SECTIONS:
                # Flatten only the config sections that correspond to CLI arguments
                self._flatten_dict(value, flattened_dict, f"{key}-")
            # Ignore other sections like 'templates' and 'tests' - they shouldn't become CLI arguments

        for key in self.TOP_LEVEL_CLI_KEYS:
            if key in config_data:
                value = config_data[key]
                if not isinstance(value, (str, int, float)):
                    raise ValueError(f"Config property `{key}` must be a scalar value")
                flattened_dict[key] = str(value)

        return flattened_dict

    def _flatten_dict(self, nested_dict, flattened_dict, prefix=''):
        """Recursively flatten nested dictionaries using CLI dash-separated notation for keys."""
        if not isinstance(nested_dict, dict):
            return

        for key, value in nested_dict.items():
            new_key = f"{prefix}{key}" if prefix else key

            # yaml keys typically use snake case
            # replace underscore with dash to convert snake case to CLI dash-separated style
            new_key = new_key.replace("_", "-")

            if isinstance(value, dict):
                # Recursively process nested dictionaries
                self._flatten_dict(value, flattened_dict, f"{new_key}-")
            else:
                # Add leaf values to the flattened dictionary
                # Value must be cast to string here, so arg parser can cast from string to expected type later
                flattened_dict[new_key] = str(value)

    def get_syntax_description(self):
        return ""


def add_service_option_groups(parser) -> None:
    """Add importer and integration option groups to a parser."""
    CsvConfig.add_parser_args(parser.add_argument_group('CSV Options', 'Options for CSV configuration'))
    GraphiteConfig.add_parser_args(parser.add_argument_group('Graphite Options', 'Options for Graphite configuration'))
    GrafanaConfig.add_parser_args(parser.add_argument_group('Grafana Options', 'Options for Grafana configuration'))
    SlackConfig.add_parser_args(parser.add_argument_group('Slack Options', 'Options for Slack configuration'))
    PostgresConfig.add_parser_args(parser.add_argument_group('PostgreSQL Options', 'Options for PostgreSQL configuration'))
    BigQueryConfig.add_parser_args(parser.add_argument_group('BigQuery Options', 'Options for BigQuery configuration'))
    InfluxDBConfig.add_parser_args(parser.add_argument_group('InfluxDB Options', 'Options for InfluxDB 3 configuration'))


def argument_group(parser, title: str):
    """Return the existing argument group named `title` on `parser`.

    Subparsers inherit the service option groups from the shared parent parser,
    so options that belong to a service must be added to that service's group
    instead of the parser's default group. Falls back to creating the group if
    it is not present.
    """
    for group in parser._action_groups:
        if group.title == title:
            return group
    return parser.add_argument_group(title)


def create_subparser_parent() -> configargparse.ArgumentParser:
    """Create a parent parser for subparsers that accepts --config-file and service options."""
    parent = configargparse.ArgumentParser(add_help=False)
    parent.add_argument('--config-file', help='Otava config file path', env_var="OTAVA_CONFIG")
    add_service_option_groups(parent)
    # Shared defaults and environment settings are handled by the root parser.
    # Subcommands should only apply explicit command-line overrides.
    for action in parent._actions:
        action.default = configargparse.SUPPRESS
        # Keep the hint visible without reapplying the environment value.
        if action.env_var and action.help != configargparse.SUPPRESS:
            action.help = f"{action.help or ''} [env var: {action.env_var}]"
        action.env_var = None
    return parent


def create_config_parser() -> configargparse.ArgumentParser:
    parser = configargparse.ArgumentParser(
        add_help=False,
        config_file_parser_class=NestedYAMLConfigFileParser,
        default_config_files=[
            Path().home() / ".otava/conf.yaml",
            Path().home() / ".otava/otava.yaml",
        ],
        allow_abbrev=False,  # required for correct parsing of nested values from config file
    )
    parser.add_argument('--config-file', is_config_file=True, help='Otava config file path', env_var="OTAVA_CONFIG")
    parser.add_argument('--branch', help=configargparse.SUPPRESS, default=configargparse.SUPPRESS)
    add_service_option_groups(parser)
    return parser


def load_config_from_file(config_file: str, arg_overrides: Optional[List[str]] = None) -> Config:
    if arg_overrides is None:
        arg_overrides = []
    arg_overrides.extend(["--config-file", config_file])
    args, _ = create_config_parser().parse_known_args(args=arg_overrides)
    return load_config_from_parser_args(args)
