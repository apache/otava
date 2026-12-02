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

from otava.postgres import Postgres, PostgresConfig


class _Pg8000Cursor:
    """Matches pg8000: the default argument is (), and len(args) runs first."""

    description = [("value",)]

    def __init__(self):
        self.calls = []

    def execute(self, operation, args=()):
        if len(args) == 0:
            self.calls.append((operation, ()))
            return
        self.calls.append((operation, args))

    def fetchall(self):
        return [(1,)]


class _Conn:
    def __init__(self):
        self.cursor_obj = _Pg8000Cursor()

    def cursor(self):
        return self.cursor_obj


def _client():
    client = Postgres(PostgresConfig("localhost", 5432, "user", "password", "db"))
    conn = _Conn()
    setattr(client, "_Postgres__conn", conn)
    return client, conn


def test_fetch_data_without_params_does_not_pass_none():
    client, conn = _client()
    columns, rows = client.fetch_data("SELECT 1")
    assert columns == ["value"]
    assert rows == [(1,)]
    assert conn.cursor_obj.calls == [("SELECT 1", ())]


def test_fetch_data_forwards_a_parameter_tuple():
    client, conn = _client()
    client.fetch_data("SELECT %s", ("main",))
    assert conn.cursor_obj.calls == [("SELECT %s", ("main",))]
