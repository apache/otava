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
from datetime import datetime
from typing import Dict, List

import pytest
from dateutil import tz

from otava.data_selector import DataSelector
from otava.series import Metric, Series
from otava.slack import NotificationError, SlackNotification, SlackNotifier

NOTIFICATION_CHANNELS = ["a-channel", "b-channel"]


class DispatchTrackingMockClient:
    def __init__(self):
        self.dispatches: Dict[str, List[List[object]]] = {}

    def chat_postMessage(self, channel: str = None, blocks: List[object] = None):
        if not channel or not blocks:
            raise NotificationError(f"Invalid dispatch: {channel} {blocks}")
        if channel not in self.dispatches:
            self.dispatches[channel] = []
        self.dispatches[channel].append(blocks)


def test_blocks_dispatch():
    series1 = [
        1.02,
        0.95,
        0.99,
        1.00,
        1.12,
        0.90,
        0.50,
        0.51,
        0.48,
        0.48,
        0.55,
        0.26,
        0.27,
        0.25,
        0.26,
        0.24,
    ]
    series2 = [
        2.02,
        2.03,
        2.01,
        2.04,
        1.82,
        1.85,
        1.79,
        1.81,
        1.80,
        1.76,
        1.78,
        1.59,
        1.51,
        1.50,
        1.56,
        1.58,
    ]
    time = list(range(len(series1)))
    test = Series(
        "test",
        branch=None,
        time=time,
        metrics={"series1": Metric(), "series2": Metric()},
        data={"series1": series1, "series2": series2},
        attributes={},
    )
    data_selector = DataSelector()
    since_time = datetime(1970, 1, 1, tzinfo=tz.UTC)
    data_selector.since_time = since_time
    data_selector.until_time = datetime(1970, 1, 1, hour=1, tzinfo=tz.UTC)
    analyzed_series = test.analyze()
    mock_client = DispatchTrackingMockClient()
    notifier = SlackNotifier(client=mock_client)
    notifier.notify(
        test_analyzed_series={"test": analyzed_series},
        selector=data_selector,
        channels=NOTIFICATION_CHANNELS,
        since=since_time,
    )
    dispatches = mock_client.dispatches

    assert list(dispatches.keys()) == NOTIFICATION_CHANNELS, "Wrong channels were notified"
    for channel in NOTIFICATION_CHANNELS:
        assert len(dispatches[channel]) == 1, "Unexpected number of Slack messages created"
        with open("tests/resources/expected-slack-blocks.json", "r") as f:
            assert dispatches[channel][0] == json.loads(f.read())


@pytest.mark.parametrize("description", [None, "Data Selection\nbranch: main"])
def test_insufficient_data_dispatch_with_since_single_test(description):
    since_time = datetime(2026, 1, 1, tzinfo=tz.UTC)
    dispatches = SlackNotification(
        {"failing_test": None},
        data_selection_description=description,
        since=since_time,
    ).create_dispatches()

    assert len(dispatches) == 1
    blocks = dispatches[0]
    assert blocks[0]["type"] == "header"
    assert "insufficient data" in blocks[0]["text"]["text"]
    assert blocks[-1] == {
        "type": "section",
        "text": {"type": "plain_text", "text": "failing_test"},
    }
    expected_len = 3 if description else 2
    assert len(blocks) == expected_len


def test_insufficient_data_notifier_sends_single_test_when_since_is_set():
    since_time = datetime(2026, 1, 1, tzinfo=tz.UTC)
    selector = DataSelector()
    selector.since_time = since_time
    mock_client = DispatchTrackingMockClient()
    notifier = SlackNotifier(client=mock_client)

    notifier.notify(
        test_analyzed_series={"failing_test": None},
        selector=selector,
        channels=["alerts"],
        since=since_time,
    )

    assert list(mock_client.dispatches.keys()) == ["alerts"]
    assert len(mock_client.dispatches["alerts"]) == 1
    blocks = mock_client.dispatches["alerts"][0]
    assert blocks[-1]["text"]["text"] == "failing_test"


@pytest.mark.parametrize(
    ("description", "test_count"),
    [
        (None, 50),  # 1 header + 49 tests in page 1, 1 trailing test in page 2
        ("Data Selection\nbranch: main", 49),  # 2 header blocks + 48 tests in page 1, 1 in page 2
    ],
)
def test_insufficient_data_dispatch_with_since_trailing_page_single_test(description, test_count):
    since_time = datetime(2026, 1, 1, tzinfo=tz.UTC)
    tests = {f"test_{i}": None for i in range(test_count)}
    dispatches = SlackNotification(
        tests,
        data_selection_description=description,
        since=since_time,
    ).create_dispatches()

    assert len(dispatches) == 2
    assert len(dispatches[0]) == 50
    header_len = 2 if description else 1
    assert len(dispatches[1]) == header_len + 1
    assert dispatches[1][-1]["text"]["text"] == f"test_{test_count - 1}"


def test_no_dispatches_when_no_changes_and_no_insufficient_data():
    series = Series(
        "stable_test",
        branch=None,
        time=[0, 1, 2, 3, 4],
        metrics={"m1": Metric()},
        data={"m1": [1.0, 1.0, 1.0, 1.0, 1.0]},
        attributes={},
    )
    dispatches = SlackNotification(
        {"stable_test": series.analyze()},
        data_selection_description="Data Selection\nbranch: main",
        since=datetime(2026, 1, 1, tzinfo=tz.UTC),
    ).create_dispatches()

    assert dispatches == []
