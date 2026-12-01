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

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    from pg8000.dbapi import Connection
else:
    Connection = Any

from otava._optional import import_optional_dependency
from otava.change_point_divisive.base import ChangePointGroup, ChangePointSerializer
from otava.test_config import PostgresTestConfig


def _pg8000_module():
    pg8000 = import_optional_dependency("pg8000", "postgres")
    pg8000.dbapi.paramstyle = "pyformat"
    return pg8000


@dataclass
class PostgresConfig:
    NAME = "postgres"

    hostname: str
    port: int
    username: str
    password: str
    database: str

    @staticmethod
    def add_parser_args(arg_group):
        arg_group.add_argument("--postgres-hostname", help="PostgreSQL server hostname", env_var="POSTGRES_HOSTNAME")
        arg_group.add_argument("--postgres-port", type=int, help="PostgreSQL server port", env_var="POSTGRES_PORT")
        arg_group.add_argument("--postgres-username", help="PostgreSQL username", env_var="POSTGRES_USERNAME")
        arg_group.add_argument("--postgres-password", help="PostgreSQL password", env_var="POSTGRES_PASSWORD")
        arg_group.add_argument("--postgres-database", help="PostgreSQL database name", env_var="POSTGRES_DATABASE")

    @staticmethod
    def from_parser_args(args):
        return PostgresConfig(
            hostname=getattr(args, 'postgres_hostname', None),
            port=getattr(args, 'postgres_port', None),
            username=getattr(args, 'postgres_username', None),
            password=getattr(args, 'postgres_password', None),
            database=getattr(args, 'postgres_database', None)
        )


@dataclass
class PostgresError(Exception):
    message: str


class Postgres:
    __conn = None
    __config = None

    def __init__(self, config: PostgresConfig):
        self.__config = config

    def __get_conn(self) -> Connection:
        if self.__conn is None:
            pg8000 = _pg8000_module()
            self.__conn = pg8000.dbapi.Connection(
                host=self.__config.hostname,
                port=self.__config.port,
                user=self.__config.username,
                password=self.__config.password,
                database=self.__config.database,
            )
        return self.__conn

    def fetch_data(self, query: str, params: tuple = None):
        cursor = self.__get_conn().cursor()
        if params is None:
            cursor.execute(query)
        else:
            cursor.execute(query, params)
        columns = [c[0] for c in cursor.description]
        return (columns, cursor.fetchall())

    def insert_change_point(
        self,
        test: PostgresTestConfig,
        metric_name: str,
        attributes: Dict,
        change_point_group: ChangePointGroup,
    ):
        cursor = self.__get_conn().cursor()
        change_point = ChangePointSerializer(change_point_group[metric_name])
        parameters = {
            **attributes,
            test.time_column: datetime.utcfromtimestamp(change_point_group.time),
            "forward_change_percent": change_point.forward_change_percent(),
            "backward_change_percent": change_point.backward_change_percent(),
            "p_value": change_point.stats.pvalue,
        }
        update_stmt = test.update_stmt.format(metric=metric_name)
        cursor.execute(update_stmt, parameters)
        self.__get_conn().commit()
