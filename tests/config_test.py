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
import os
import subprocess
import sys
import tempfile
from io import StringIO

import pytest

from otava.config import (
    ConfigError,
    NestedYAMLConfigFileParser,
    load_config_from_file,
    load_config_from_parser_args,
)
from otava.main import create_otava_cli_parser, data_selector_from_args, script_main
from otava.test_config import (
    CsvTestConfig,
    GraphiteTestConfig,
    HistoStatTestConfig,
    create_csv_test_config,
)


def test_load_graphite_tests():
    config = load_config_from_file("tests/resources/sample_config.yaml")
    tests = config.tests
    assert len(tests) == 4
    test = tests["remote1"]
    assert isinstance(test, GraphiteTestConfig)
    assert len(test.metrics) == 7
    print(test.metrics)
    assert test.prefix == "performance_regressions.my_product.%{BRANCH}.test1"
    assert test.metrics["throughput"].name == "throughput"
    assert test.metrics["throughput"].suffix is not None
    assert test.metrics["p50"].name == "p50"
    assert test.metrics["p50"].direction == -1
    assert test.metrics["p50"].scale == 1.0e-6
    assert test.metrics["p50"].suffix is not None


def test_load_tests_defined_with_yaml_anchors():
    config = load_config_from_file("tests/resources/sample_config.yaml")
    test = config.tests["remote2"]
    assert isinstance(test, GraphiteTestConfig)
    assert len(test.metrics) == 7
    assert test.metrics["max"].scale == 1.0e-6
    assert test.metrics["max"].suffix == "write.result-success.max"


def test_inherit_property_is_rejected(tmp_path):
    config_file = tmp_path / "otava.yaml"
    config_file.write_text(
        "tests:\n"
        "  test1:\n"
        "    type: csv\n"
        "    file: data.csv\n"
        "    inherit: common\n"
    )

    with pytest.raises(ConfigError, match="removed `inherit` property"):
        load_config_from_file(str(config_file))


def test_load_csv_tests():
    config = load_config_from_file("tests/resources/sample_config.yaml")
    tests = config.tests
    assert len(tests) == 4
    test = tests["local1"]
    assert isinstance(test, CsvTestConfig)
    assert len(test.metrics) == 2
    assert len(test.attributes) == 1
    assert test.file == "tests/resources/sample.csv"
    assert test.csv_options.delimiter == ","
    assert test.csv_options.quote_char == "'"

    test = tests["local2"]
    assert isinstance(test, CsvTestConfig)
    assert len(test.metrics) == 2
    assert test.metrics["m1"].column == "metric1"
    assert test.metrics["m1"].direction == 1
    assert test.metrics["m2"].column == "metric2"
    assert test.metrics["m2"].direction == -1
    assert len(test.attributes) == 1
    assert test.file == "tests/resources/sample.csv"


def test_per_test_csv_quote_character_config_name():
    test = create_csv_test_config(
        "local",
        {"file": "sample.csv", "metrics": [], "csv_options": {"quote_char": "|"}},
    )

    assert test.csv_options.quote_char == "|"


def test_global_csv_quote_character_config_name():
    parser = NestedYAMLConfigFileParser()
    result = parser.parse(StringIO("csv:\n  quote_char: '|'\n"))

    assert result == {"csv-quote-char": "|"}


@pytest.mark.parametrize("option", ["--csv-delimiter", "--csv-quote-char"])
def test_csv_options_reject_multiple_characters(option, tmp_path):
    config_file = tmp_path / "otava.yaml"
    config_file.write_text("tests: {}\n")

    with pytest.raises(SystemExit):
        load_config_from_file(str(config_file), arg_overrides=[option, "::"])


@pytest.mark.parametrize("key", ["delimiter", "quote_char"])
def test_csv_config_file_options_reject_multiple_characters(key, tmp_path):
    config_file = tmp_path / "otava.yaml"
    config_file.write_text(f'csv:\n  {key}: "::"\ntests: {{}}\n')

    with pytest.raises(SystemExit):
        load_config_from_file(str(config_file))


def test_load_test_groups():
    config = load_config_from_file("tests/resources/sample_config.yaml")
    groups = config.test_groups
    assert len(groups) == 2
    assert len(groups["remote"]) == 2


def test_load_histostat_config():
    config = load_config_from_file("tests/resources/histostat_test_config.yaml")
    tests = config.tests
    assert len(tests) == 1
    test = tests["histostat-sample"]
    assert isinstance(test, HistoStatTestConfig)
    # 14 tags * 12 tag_metrics == 168 unique metrics
    assert len(test.fully_qualified_metric_names()) == 168


@pytest.mark.parametrize(
    "config_property",
    [
        # property, accessor, env_var, cli_flag, [config value, env value, cli value]
        ("slack_token", lambda c: c.slack.bot_token, "SLACK_BOT_TOKEN", "--slack-token"),
        ("bigquery_project_id", lambda c: c.bigquery.project_id, "BIGQUERY_PROJECT_ID", "--bigquery-project-id"),
        ("bigquery_dataset", lambda c: c.bigquery.dataset, "BIGQUERY_DATASET", "--bigquery-dataset"),
        ("bigquery_credentials", lambda c: c.bigquery.credentials, "BIGQUERY_VAULT_SECRET", "--bigquery-credentials"),
        ("grafana_url", lambda c: c.grafana.url, "GRAFANA_ADDRESS", "--grafana-url"),
        ("grafana_user", lambda c: c.grafana.user, "GRAFANA_USER", "--grafana-user"),
        ("grafana_password", lambda c: c.grafana.password, "GRAFANA_PASSWORD", "--grafana-password"),
        ("graphite_url", lambda c: c.graphite.url, "GRAPHITE_ADDRESS", "--graphite-url"),
        ("postgres_hostname", lambda c: c.postgres.hostname, "POSTGRES_HOSTNAME", "--postgres-hostname"),
        ("postgres_port", lambda c: c.postgres.port, "POSTGRES_PORT", "--postgres-port", 1111, 2222, 3333),
        ("postgres_username", lambda c: c.postgres.username, "POSTGRES_USERNAME", "--postgres-username"),
        ("postgres_password", lambda c: c.postgres.password, "POSTGRES_PASSWORD", "--postgres-password"),
        ("postgres_database", lambda c: c.postgres.database, "POSTGRES_DATABASE", "--postgres-database"),
        ("csv_delimiter", lambda c: c.csv.delimiter, "CSV_DELIMITER", "--csv-delimiter", ";", "|", "\t"),
        ("csv_quote_char", lambda c: c.csv.quote_char, "CSV_QUOTE_CHAR", "--csv-quote-char", "'", "|", "`"),
    ],
    ids=lambda v: v[0],  # use the property name for the parameterized test name
)
def test_configuration_substitutions(config_property):
    config_file = "tests/resources/substitution_test_config.yaml"
    accessor = config_property[1]

    if len(config_property) == 4:
        config_value = f"config_{config_property[0]}"
        env_config_value = f"env_{config_property[0]}"
        cli_config_value = f"cli_{config_property[0]}"
    else:
        config_value = config_property[4]
        env_config_value = config_property[5]
        cli_config_value = config_property[6]

    # test value from config file
    config = load_config_from_file(config_file)
    assert accessor(config) == config_value

    # test env var overrides values from config file
    os.environ[config_property[2]] = str(env_config_value)
    try:
        config = load_config_from_file(config_file)
        assert accessor(config) == env_config_value
    finally:
        os.environ.pop(config_property[2])

    # test cli values override values from config file
    config = load_config_from_file(config_file, arg_overrides=[config_property[3], str(cli_config_value)])
    assert accessor(config) == cli_config_value

    # test cli values override values from config file and env var
    os.environ[config_property[2]] = str(env_config_value)
    try:
        config = load_config_from_file(config_file, arg_overrides=[config_property[3], str(cli_config_value)])
        assert accessor(config) == cli_config_value
    finally:
        os.environ.pop(config_property[2])


def test_config_section_yaml_parser_flattens_only_config_sections():
    """Test that NestedYAMLConfigFileParser only flattens the specified config sections."""

    parser = NestedYAMLConfigFileParser()
    test_yaml = """
graphite:
  url: http://example.com
  timeout: 30
slack:
  bot_token: test-token
  channel: "#alerts"
postgres:
  hostname: localhost
  port: 5432
templates:
    aggregate_mem:
      type: postgres
      time_column: commit_ts
      attributes: [experiment_id, config_id, commit]
      metrics:
        process_cumulative_rate_mean:
          direction: 1
          scale: 1
        process_cumulative_rate_stderr:
          direction: -1
          scale: 1
        process_cumulative_rate_diff:
          direction: -1
          scale: 1
      query: |
        SELECT e.commit,
               e.commit_ts,
               r.process_cumulative_rate_mean,
               r.process_cumulative_rate_stderr,
               r.process_cumulative_rate_diff,
               r.experiment_id,
               r.config_id
        FROM results r
        INNER JOIN configs c ON r.config_id = c.id
        INNER JOIN experiments e ON r.experiment_id = e.id
        WHERE e.exclude_from_analysis = false AND
              e.branch = 'trunk' AND
              e.username = 'ci' AND
              c.store = 'MEM' AND
              c.cache = true AND
              c.benchmark = 'aggregate' AND
              c.instance_type = 'ec2i3.large'
        ORDER BY e.commit_ts ASC;
"""

    stream = StringIO(test_yaml)
    result = parser.parse(stream)

    # Should flatten config sections
    expected_keys = {
        'graphite-url', 'graphite-timeout',
        'slack-bot-token', 'slack-channel',
        'postgres-hostname', 'postgres-port'
    }

    assert set(result.keys()) == expected_keys
    assert result['graphite-url'] == 'http://example.com'
    assert result['graphite-timeout'] == '30'
    assert result['slack-bot-token'] == 'test-token'
    assert result['slack-channel'] == '#alerts'
    assert result['postgres-hostname'] == 'localhost'
    assert result['postgres-port'] == '5432'

    # Should NOT contain any keys from ignored sections
    ignored_sections = {'templates', 'tests', 'test_groups'}
    for key in result.keys():
        section = key.split('-')[0]
        assert section not in ignored_sections, f"Found key '{key}' from ignored section '{section}'"


def test_csv_configargparse_options_apply_to_csv_tests():
    config = load_config_from_file(
        "tests/resources/sample_config.yaml",
        arg_overrides=["--csv-delimiter", ";", "--csv-quote-char", "'"],
    )

    assert config.tests["local1"].csv_options.delimiter == ";"
    assert config.tests["local1"].csv_options.quote_char == "'"
    assert config.tests["local2"].csv_options.delimiter == ";"
    assert config.tests["local2"].csv_options.quote_char == "'"


@pytest.mark.parametrize(
    "args",
    [
        ["--csv-delimiter", ";", "analyze", "local1"],
        ["analyze", "local1", "--csv-delimiter", ";"],
    ],
)
def test_csv_cli_options_can_appear_before_or_after_subcommand(args):
    parsed = create_otava_cli_parser().parse_args(args)

    assert parsed.csv_delimiter == ";"


def test_cli_precedence_over_env_vars():
    """Test that CLI arguments take precedence over environment variables."""

    # Set up environment variables
    env_vars = {
        "POSTGRES_HOSTNAME": "env-host.com",
        "POSTGRES_PORT": "5433",
        "POSTGRES_DATABASE": "env_db",
        "SLACK_BOT_TOKEN": "env-slack-token",
    }

    for key, value in env_vars.items():
        os.environ[key] = value

    # Create a simple config file
    config_content = """
postgres:
  hostname: config_host
  port: 5432
  database: config_db
  username: config_user
  password: config_pass

slack:
  token: config_slack_token
"""

    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
            f.write(config_content)
            config_file_path = f.name

        try:
            # Test 1: Only environment variables (no CLI overrides)
            config_env_only = load_config_from_file(config_file_path)

            # Environment variables should override config file values
            assert config_env_only.postgres.hostname == "env-host.com"
            assert config_env_only.postgres.port == 5433
            assert config_env_only.postgres.database == "env_db"
            assert config_env_only.slack.bot_token == "env-slack-token"

            # Values without env vars should use config file values
            assert config_env_only.postgres.username == "config_user"
            assert config_env_only.postgres.password == "config_pass"

            # Test 2: CLI arguments should override environment variables
            cli_overrides = [
                "--postgres-hostname",
                "cli-host.com",
                "--postgres-port",
                "5434",
                "--slack-token",
                "cli-slack-token",
            ]

            config_cli_override = load_config_from_file(
                config_file_path, arg_overrides=cli_overrides
            )

            # CLI overrides should win
            assert config_cli_override.postgres.hostname == "cli-host.com"
            assert config_cli_override.postgres.port == 5434
            assert config_cli_override.slack.bot_token == "cli-slack-token"

            # Values without CLI override should still use env vars
            assert config_cli_override.postgres.database == "env_db"
            assert config_cli_override.postgres.username == "config_user"
            assert config_cli_override.postgres.password == "config_pass"

        finally:
            os.unlink(config_file_path)

    finally:
        # Clean up environment variables
        for key in env_vars:
            if key in os.environ:
                del os.environ[key]


def test_unknown_argument_raises_error(capsys):
    """Test that unknown arguments raise an error."""
    parser = create_otava_cli_parser()

    # Unknown argument should cause SystemExit
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["--banana", "list-groups"])

    # argparse exits with code 2 for invalid arguments
    assert exc_info.value.code == 2

    # Check error message
    captured = capsys.readouterr()
    assert "unrecognized arguments: --banana" in captured.err


@pytest.fixture
def cli_config_file(tmp_path, monkeypatch):
    # Keep the caller's environment from masking whether values come from YAML.
    for name in ("OTAVA_CONFIG", "GRAFANA_ADDRESS", "GRAFANA_USER", "GRAFANA_PASSWORD",
                 "POSTGRES_HOSTNAME", "POSTGRES_PORT", "CSV_DELIMITER"):
        monkeypatch.delenv(name, raising=False)
    # Include a test definition and nested service settings to exercise both paths through YAML.
    path = tmp_path / "otava.yaml"
    path.write_text(
        "grafana:\n"
        "  url: https://configured.example/\n"
        "  user: configured-user\n"
        "postgres:\n"
        "  hostname: configured-host\n"
        "  port: 5433\n"
        "csv:\n"
        "  delimiter: ';'\n"
        "tests:\n"
        "  sample:\n"
        "    type: csv\n"
        "    file: data.csv\n"
        "    time_column: time\n"
        "    metrics: [value]\n"
    )
    return path


@pytest.mark.parametrize("command", [
    ["list-tests"], ["list-groups"], ["list-metrics", "sample"],
    ["analyze", "sample"],
    ["remove-annotations", "sample"], ["validate"],
])
@pytest.mark.parametrize("position", ["before", "after", "env"])
def test_cli_reads_config_file_in_each_supported_position(cli_config_file, monkeypatch, command, position):
    # Given a YAML file selected through either parser or through OTAVA_CONFIG
    if position == "env":
        monkeypatch.setenv("OTAVA_CONFIG", str(cli_config_file))
        args = command
    else:
        option = ["--config-file", str(cli_config_file)]
        args = option + command if position == "before" else command + option

    # When Otava parses the command and loads its configuration
    parsed = create_otava_cli_parser().parse_args(args)
    config = load_config_from_parser_args(parsed)

    # Then the selected path survives subcommand parsing, and both the test definition
    # and the nested settings reach the loaded configuration.
    assert parsed.config_file == str(cli_config_file)
    assert list(config.tests) == ["sample"]
    assert config.grafana.url == "https://configured.example/"
    assert config.grafana.user == "configured-user"
    assert config.postgres.hostname == "configured-host"
    assert config.postgres.port == 5433
    assert config.csv.delimiter == ";"


@pytest.mark.parametrize("position", ["before", "after"])
def test_cli_config_and_service_options_override_environment(cli_config_file, tmp_path, monkeypatch, position):
    # Given conflicting environment values and explicit CLI options on either side of list-tests
    other = tmp_path / "other.yaml"
    other.write_text("tests: {}\n")
    monkeypatch.setenv("OTAVA_CONFIG", str(other))
    monkeypatch.setenv("GRAFANA_ADDRESS", "https://environment.example/")
    options = ["--config-file", str(cli_config_file), "--grafana-url", "https://cli.example/"]
    args = options + ["list-tests"] if position == "before" else ["list-tests"] + options

    # When Otava resolves the configuration and service settings
    config = load_config_from_parser_args(create_otava_cli_parser().parse_args(args))

    # Then the CLI selects the file with the sample test and wins over both the
    # environment and YAML for the Grafana URL.
    assert list(config.tests) == ["sample"]
    assert config.grafana.url == "https://cli.example/"


@pytest.mark.parametrize("position", ["before", "after", "env"])
def test_list_tests_reads_selected_config_file(cli_config_file, monkeypatch, capsys, caplog, position):
    # Given a config file selected with --config-file=... or OTAVA_CONFIG
    if position == "env":
        monkeypatch.setenv("OTAVA_CONFIG", str(cli_config_file))
        args = ["list-tests"]
    else:
        option = [f"--config-file={cli_config_file}"]
        args = option + ["list-tests"] if position == "before" else ["list-tests"] + option

    # When the CLI entry point runs list-tests
    script_main(args=args)

    # Then it prints the configured test instead of warning that the config is missing.
    assert "sample" in capsys.readouterr().out
    assert "configuration file not found" not in caplog.text


@pytest.mark.parametrize("override", [None, "cli-branch"])
def test_subcommand_environment_options_remain_available(cli_config_file, monkeypatch, override):
    # Given BRANCH for analyze, optionally overridden by an explicit --branch
    monkeypatch.setenv("BRANCH", "environment-branch")
    args = ["--config-file", str(cli_config_file), "analyze", "sample"]
    if override:
        args += ["--branch", override]

    # When Otava parses the analyze command
    parsed = create_otava_cli_parser().parse_args(args)

    # Then the selector uses BRANCH unless --branch was supplied.
    assert data_selector_from_args(parsed).branch == (override or "environment-branch")


@pytest.mark.parametrize("metrics", ["[123]", "{123: {direction: -1}}"])
def test_numeric_metric_names(tmp_path, monkeypatch, capsys, metrics):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data.csv").write_text("time,123\n2026-01-01,10\n2026-01-02,11\n")
    config_file = tmp_path / "otava.yaml"
    config_file.write_text(
        f"tests:\n  sample:\n    type: csv\n    file: data.csv\n    metrics: {metrics}\n"
    )

    script_main(args=["--config-file", str(config_file), "analyze", "sample", "--metrics", "123"])

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["time", "123"]
    assert [line.split()[-1] for line in lines[2:4]] == ["10", "11"]


@pytest.mark.parametrize("test_type", ["csv", "json"])
def test_files_are_read_as_utf8_in_any_locale(tmp_path, test_type):
    data_file = tmp_path / f"data.{test_type}"
    if test_type == "csv":
        content = "time,latência\n2026-01-01,10\n"
    else:
        content = '[{"timestamp": 1767225600, "metrics": [{"name": "latência", "value": 10}]}]'
    data_file.write_text(content, encoding="utf-8")
    config_file = tmp_path / "otava.yaml"
    config_file.write_text(
        f"tests:\n  sample:\n    type: {test_type}\n    file: '{data_file}'\n    metrics: [latência]\n",
        encoding="utf-8",
    )

    # The locale is chosen when Python starts, so this needs a new process
    env = {
        **os.environ,
        "LC_ALL": "C",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONUTF8": "0",
        "PYTHONIOENCODING": "utf-8",
    }
    result = subprocess.run(
        [sys.executable, "-m", "otava.main", "--config-file", str(config_file), "analyze", "sample"],
        capture_output=True,
        encoding="utf-8",
        env=env,
    )

    assert "latência" in result.stdout, result.stderr
