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

from dataclasses import asdict, dataclass
from datetime import datetime
from html import escape
from typing import List, Optional

from pytz import UTC

from otava._optional import import_optional_dependency

# Grafana returns only 100 annotations unless the request sets a limit
INITIAL_ANNOTATIONS_LIMIT = 1000


def _requests_module():
    return import_optional_dependency("requests", "grafana")


@dataclass
class GrafanaConfig:
    NAME = "grafana"

    url: str
    user: str
    password: str

    @staticmethod
    def add_parser_args(arg_group):
        arg_group.add_argument("--grafana-url", help="Grafana server URL", env_var="GRAFANA_ADDRESS")
        arg_group.add_argument("--grafana-user", help="Grafana server user", env_var="GRAFANA_USER", default="admin")
        arg_group.add_argument("--grafana-password", help="Grafana server password", env_var="GRAFANA_PASSWORD", default="admin")

    @staticmethod
    def from_parser_args(args):
        return GrafanaConfig(
            url=getattr(args, 'grafana_url', None),
            user=getattr(args, 'grafana_user', None),
            password=getattr(args, 'grafana_password', None)
        )


@dataclass
class GrafanaError(Exception):
    message: str


@dataclass
class Annotation:
    id: Optional[int]
    time: datetime
    text: str  # Grafana API "text" field; the annotation body may contain HTML
    tags: List[str]


class Grafana:
    url: str
    __user: str
    __password: str

    def __init__(self, grafana_conf: GrafanaConfig):
        self.url = grafana_conf.url
        self.__user = grafana_conf.user
        self.__password = grafana_conf.password

    def fetch_annotations(
        self, start: Optional[datetime], end: Optional[datetime], tags: List[str] = None
    ) -> List[Annotation]:
        """
        Returns all matching annotations, however many there are.

        Reference:
        - https://grafana.com/docs/grafana/latest/http_api/annotations/#find-annotations
        """
        requests = _requests_module()
        url = f"{self.url}api/annotations"
        query_parameters = {}
        if start is not None:
            query_parameters["from"] = int(start.timestamp() * 1000)
        if end is not None:
            query_parameters["to"] = int(end.timestamp() * 1000)
        if tags is not None:
            query_parameters["tags"] = [escape(tag) for tag in tags]
        limit = INITIAL_ANNOTATIONS_LIMIT
        try:
            while True:
                query_parameters["limit"] = limit
                response = requests.get(
                    url=url, params=query_parameters, auth=(self.__user, self.__password)
                )
                response.raise_for_status()
                json = response.json()
                if len(json) < limit:
                    break
                # There may be more. The API has no offset, and paging by time could miss
                # annotations with equal timestamps, so ask again with a higher limit.
                limit *= 10

            annotations = []
            for annotation_json in json:
                annotation = Annotation(
                    id=annotation_json["id"],
                    time=datetime.fromtimestamp(float(annotation_json["time"]) / 1000, tz=UTC),
                    text=annotation_json["text"],
                    tags=annotation_json["tags"],
                )
                annotations.append(annotation)

            return annotations

        except KeyError as err:
            raise GrafanaError(f"Missing field {err.args[0]}")
        except requests.exceptions.HTTPError as err:
            raise GrafanaError(str(err))

    def delete_annotations(self, *ids: int):
        """
        Reference:
        - https://grafana.com/docs/grafana/latest/http_api/annotations/#delete-annotation-by-id
        """
        requests = _requests_module()
        url = f"{self.url}api/annotations"
        for annotation_id in ids:
            annotation_url = f"{url}/{annotation_id}"
            try:
                response = requests.delete(url=annotation_url, auth=(self.__user, self.__password))
                response.raise_for_status()
            except requests.exceptions.HTTPError as err:
                raise GrafanaError(str(err))

    def create_annotations(self, *annotations: Annotation):
        """
        Reference:
        - https://grafana.com/docs/grafana/latest/http_api/annotations/#create-annotation
        """
        requests = _requests_module()
        try:
            url = f"{self.url}api/annotations"
            for annotation in annotations:
                data = asdict(annotation)
                data["tags"] = [escape(tag) for tag in annotation.tags]
                data["time"] = int(annotation.time.timestamp() * 1000)
                del data["id"]
                response = requests.post(url=url, json=data, auth=(self.__user, self.__password))
                response.raise_for_status()
        except requests.exceptions.HTTPError as err:
            raise GrafanaError(str(err))
