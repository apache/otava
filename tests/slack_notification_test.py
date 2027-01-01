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
    dispatches: Dict[str, List[List[object]]] = dict()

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


@pytest.mark.parametrize(
    "before, after, direction, expected",
    [
        (0, 5, -1, ":red_circle: *metric*: n/a"),
        (0, 5, 1, ":large_blue_circle: *metric*: n/a"),
        (0, 5, 0, ":large_blue_circle: *metric*: n/a"),
        (-10, -20, 1, ":red_circle: *metric*: -100%"),
        (-10, -5, 1, ":large_blue_circle: *metric*: 50%"),
        (-10, -5, -1, ":red_circle: *metric*: 50%"),
        (-10, -10.1, 1, ":red_circle: *metric*: -1.0%"),
        (10, 5, 1, ":red_circle: *metric*: -50%"),
        (10, 20, 1, ":large_blue_circle: *metric*: 100%"),
    ],
)
def test_change_summary_zero_and_negative_means(before, after, direction, expected):
    series = Series(
        "test",
        branch=None,
        time=list(range(40)),
        metrics={"metric": Metric(direction, 1.0)},
        data={"metric": [before] * 20 + [after] * 20},
        attributes={},
    )
    dispatches = SlackNotification({"test": series.analyze()}).create_dispatches()
    assert len(dispatches) == 1
    test_name, summary = dispatches[0][-1]["fields"]
    assert test_name["text"] == "*test*"
    assert summary["text"] == expected + "\n"
