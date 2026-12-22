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
"""
Hierarchy of ChangePoint classes:

    CandidateChangePoint   <-->   ChangePoint   --> ChangePointSerializer
      .index                       .index                .to_json()
                               ,   .stats                .get_this_or_that()
                                      ^
                             /         `------BaseStats
                                               ^  .pvalue
                           /                   `
                                                `GenericStats
                         /                       TTestStats
                                                 PermutationStats
                       /
              ChangePointGroup
                 .time
                 .attributes.commit
                 .changes[metric, ChangePoint]
                 # Essentially a row: One or more ChangePoint at the same commit/time

                /
            ChangePoints
               # Typically all change points for a given test / run / etc
            ^
            |
                                                   ^
        ChangePointsByTime                         `ChangePointsByMetric
          ._change_points: list(ChangePointGroup)    ._change_points: dict[metric, list(ChangePointGroup)]
          .pivot()                         < - - >  .pivot()
"""

from datetime import datetime, timezone
from typing import Dict, Generic, List, Optional, Sequence, SupportsFloat, TypeVar
from warnings import warn

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

JsonScalar = str | int | float | bool | None


class DomainModel(BaseModel):
    """Shared validation and assignment semantics for domain value objects."""

    model_config = ConfigDict(validate_assignment=True, arbitrary_types_allowed=True)


class CandidateChangePoint(DomainModel):
    """Candidate for a change point. The point that maximizes Q-hat function on [start:end+1] slice"""

    index: int
    qhat: float


class BaseStats(DomainModel):
    """Abstract statistics class for change point. Implementation depends on the statistical test."""

    # The pvalue for this change point. Exact value depends on the algorithm that was used.
    pvalue: float
    mean_1: float
    mean_2: float
    std_1: float
    std_2: float

    @staticmethod
    def calculate(left: Sequence[SupportsFloat], right: Sequence[SupportsFloat], pvalue=None):
        """
        Compute basic statistics for the left and right sides of a change point.

        Returns a new BaseStats holding the mean and sample standard deviation (ddof=1)
        of each side. A singleton is assigned zero standard deviation. The p-value depends
        on the significance test used, so we cannot compute it here; if the caller already
        knows it they can pass it in, otherwise it defaults to 1.0.
        """
        if len(left) == 0 or len(right) == 0:
            raise ValueError

        if pvalue is not None and 0.0 <= pvalue <= 1.0:
            p = pvalue
        else:
            p = 1.0

        # Promote before reductions so float16/float32 rounding cannot erase
        # a difference in means or inflate the reported spread.
        left, right = np.asarray(left), np.asarray(right)
        left = left.astype(np.result_type(left.dtype, np.float64), copy=False)
        right = right.astype(np.result_type(right.dtype, np.float64), copy=False)

        return BaseStats(
            pvalue=p,
            mean_1=np.mean(left),
            mean_2=np.mean(right),
            std_1=np.std(left, ddof=1) if len(left) >= 2 else 0.0,
            std_2=np.std(right, ddof=1) if len(right) >= 2 else 0.0,
        )

    def copy(self):
        """Return a copy of these statistics, preserving the concrete (sub)class."""
        return self.model_copy(deep=True)

    def forward_rel_change(self, value_if_nan=0):
        """Relative change from left to right"""
        if self.mean_1 == 0:
            return value_if_nan

        return self.mean_2 / self.mean_1 - 1.0

    def backward_rel_change(self, value_if_nan=0):
        """Relative change from right to left"""
        if self.mean_2 == 0:
            return value_if_nan

        return self.mean_1 / self.mean_2 - 1.0

    def forward_change_percent(self) -> float:
        return self.forward_rel_change() * 100.0

    def backward_change_percent(self) -> float:
        return self.backward_rel_change() * 100.0

    def change_magnitude(self):
        """Maximum of absolutes of rel_change and rel_change_reversed"""
        return max(abs(self.forward_rel_change()), abs(self.backward_rel_change()))

    def mean_before(self):
        return self.mean_1

    def mean_after(self):
        return self.mean_2

    def stddev_before(self):
        return self.std_1

    def stddev_after(self):
        return self.std_2

    def to_json(self):
        return {
            "forward_change_percent": f"{self.forward_change_percent():-0f}",
            "magnitude": f"{self.change_magnitude():-0f}",
            "mean_before": f"{self.mean_before():-0f}",
            "stddev_before": f"{self.stddev_before():-0f}",
            "mean_after": f"{self.mean_after():-0f}",
            "stddev_after": f"{self.stddev_after():-0f}",
            "pvalue": f"{self.pvalue:-0f}",
        }


# Abstract variable type for statistics, corresponds to BaseStats class and its subclasses.
GenericStats = TypeVar("GenericStats", bound=BaseStats)


class ChangePoint(CandidateChangePoint, Generic[GenericStats]):
    """
    ChangePoint class.

    Defined by index and significance test statistic.
    This class is the basic change point that is used during computation
    and returned as a result. This class does not however carry additional
    attributes like metric, time, or commit sha. Those are in ChangePointGroup
    and ChangePoints.
    Note that while in theory the index, commit sha, an the time(stamp) should
    all be the same, in practice they aren't always. For example if at some point
    during a tests lifetime, more metrics are added to the output, then different
    metrics will have different histories and therefore their indexes start from
    different locations.
    To use time(stamp), metric name or timestamp, to access change points, please
    use the ChangePointGroup and ChangePoints classes.
    """

    stats: GenericStats
    # Which metric this change point belongs to. (This is redundant and for convenience.)
    metric: Optional[str] = None

    def copy(self):
        """
        Copy constructor.

        :return: A deep copy of self, recursively calls also stats.copy().
        """
        return self.__class__(
            index=self.index, qhat=self.qhat, stats=self.stats.copy(), metric=self.metric
        )

    @classmethod
    def from_candidate(
        cls, candidate: CandidateChangePoint, stats: GenericStats
    ) -> "ChangePoint[GenericStats]":
        return cls(
            index=candidate.index,
            qhat=candidate.qhat,
            stats=stats,
        )

    def to_candidate(self) -> CandidateChangePoint:
        """Downgrades Change Point to a Candidate Change Point. Used to recompute stats for Weak Change Points."""
        return CandidateChangePoint(index=self.index, qhat=self.qhat)

    def to_json(self):
        return self.persistence_dict()

    def forward_change_percent(self) -> float:
        return self.stats.forward_change_percent()

    def backward_change_percent(self) -> float:
        return self.stats.backward_change_percent()

    def magnitude(self) -> float:
        return self.stats.change_magnitude()

    def persistence_dict(self) -> dict:
        """The historical flat change-point document used inside persisted analyses."""
        return {
            "metric": self.metric,
            "index": int(self.index),
            "qhat": self.qhat,
            "forward_change_percent": self.forward_change_percent(),
            "magnitude": self.magnitude(),
            "mean_before": self.stats.mean_before(),
            "stddev_before": self.stats.stddev_before(),
            "mean_after": self.stats.mean_after(),
            "stddev_after": self.stats.stddev_after(),
            "pvalue": self.stats.pvalue,
        }


class ChangePointSerializer(ChangePoint):
    """
    Utility class with getters and json serialization for a ChangePoint.

    TODO: Maintaining this is tedious. We should replace it with pydantic or some
    other standard solution that provides json serialization.
    """

    def __init__(self, cp: ChangePoint[GenericStats]):
        warn(
            "ChangePointSerializer is deprecated; use ChangePoint's model-derived values instead",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(stats=cp.stats, index=cp.index, qhat=cp.qhat, metric=cp.metric)

    def forward_change_percent(self) -> float:
        return self.stats.forward_rel_change() * 100.0

    def backward_change_percent(self) -> float:
        return self.stats.backward_rel_change() * 100.0

    def magnitude(self):
        return self.stats.change_magnitude()

    def mean_before(self):
        return self.stats.mean_1

    def mean_after(self):
        return self.stats.mean_2

    def stddev_before(self):
        return self.stats.std_1

    def stddev_after(self):
        return self.stats.std_2

    def pvalue(self):
        return self.stats.pvalue

    def to_json(self):
        return self.persistence_dict()


class ChangePointGroup(DomainModel):
    """
    A group of change points on multiple metrics, at the same point in time.

    If you think of ChangePoints as a 2D table, then ChangePointGroup are rows, and the metrics are the columns.
    One ChangePointGroup has only the metrics where a ChangePoint was found at this time(stamp).
    Note that there is no .index at this level. This is because each metric is an independent sequence of results,
    and each such sequence may have started at different times in the past, and may also be missing observations
    where others do have some. Because of this, each ChangePoint has its own .index in
    ChangePointGroup.changes[metric_name].index

    :param time: The unix timestamp for the results that ChangePoint(s) were found at. Decimals are milliseconds.
    :param attributes: The attributes of the test result at this timestamp. Commit and test metadata.
    :param changes: For each metric that has a change point at this time(stamp), the ChangePoint object.
    """

    time: int | float
    attributes: Dict[str, JsonScalar]
    # ChangePointGroup.changes.keys() stores the set of metrics that were used at this ChangePointGroup.time.
    changes: Dict[str, ChangePoint]

    @field_validator("time")
    @classmethod
    def validate_time(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("time must be numeric")
        return value

    @model_validator(mode="after")
    def validate_metric_mapping(self):
        for metric, change in self.changes.items():
            if change.metric is None:
                change.metric = metric
            elif change.metric != metric:
                raise ValueError(f"metric field is not internally consistent. {metric} != {change.metric}")
        return self

    def to_json(self):
        changes = [cp.persistence_dict() for cp in self.changes.values()]

        return {
            "time": self.time,
            "attributes": self.attributes,
            "changes": changes,
        }

    def copy(self):
        new_attributes = {k: v for k, v in self.attributes.items()}
        new_changes = {metric: cp.copy() for metric, cp in self.changes.items()}
        return ChangePointGroup(time=self.time, attributes=new_attributes, changes=new_changes)

    def __getitem__(self, metric):
        return self.changes[metric]

    def metrics(self):
        return self.changes.keys()

    def commit(self):
        return self.attributes.get("commit")

    def datetime(self):
        return datetime.fromtimestamp(self.time, timezone.utc)

    def select_metrics(self, m: list[str] | str):
        if not isinstance(m, list):
            m = [m]
        filtered = ChangePointGroup(time=self.time, attributes=self.attributes, changes={})
        for metric, cp in self.changes.items():
            if metric in m:
                filtered.changes[metric] = cp
        return filtered

    def set(self, metric: str, cp: ChangePoint):
        self.changes[metric] = cp

    def __iter__(self):
        return iter([v for v in list(self.changes.values())])


class ChangePoints:
    """
    A list of ChangePointGroup objects.

    Typical usage of this would be to hold all the change points over a history of a single test,
    the test producing one or more metrics. Note that this is a sparse structure. It only
    holds ChangePoint objects at the time and metric (row and column...) that one was found.

    Specifically: it is NOT guaranteed that each row (each GhangePointGroup) has each metric.

    Companion class ChangePointsByMetric is expected to provide functionally equivalent interface, but
    storing each series separately by metric, which is used in parts of the code base, in particular, what
    Series.analyze() returns.
    Subclass ChangePointsByTime is this same class, but can be used if you explicitly want to mark the ordering used.
    """

    def __init__(self):
        """
        The constructor only creates an empty container. To build one from
        existing data, use the explicit from_list() / from_dict() classmethods.
        """
        self._change_points = []

    @classmethod
    def from_list(cls, cps: list[ChangePointGroup]):
        """Build from a list of ChangePointGroup objects, ordered by time."""
        if not isinstance(cps, list):
            raise TypeError(f"from_list() argument must be a list. Got {type(cps)}.")
        for cpg in cps:
            if not isinstance(cpg, ChangePointGroup):
                raise TypeError(
                    f"from_list() takes a list of ChangePointGroup objects. Got {type(cpg)}."
                )
        obj = cls()
        for cpg in sorted(cps, key=lambda cpg: cpg.time):
            obj.append(cpg)
        return obj

    @classmethod
    def from_dict(cls, cps: dict):
        """
        Build a ChangePointsByMetric from a dict[str, list[ChangePointGroup]].

        A dict is inherently keyed by metric, so from_dict() returns a
        ChangePointsByMetric. (This is asymmetric with from_list(), which returns
        whichever class you call it on.) ChangePointsByTime overrides this to reject
        a dict outright.
        """
        if not isinstance(cps, dict):
            raise TypeError(
                f"from_dict() takes a dict[str, list[ChangePointGroup]]. Got {type(cps)}."
            )
        obj = ChangePointsByMetric()
        for metric, cpglist in cps.items():
            for cpg in cpglist:
                if not isinstance(cpg, ChangePointGroup):
                    raise TypeError("from_dict() takes a dict[str, list[ChangePointGroup]].")
                for cp in cpg:
                    if cp.metric and cp.metric != metric:
                        raise ValueError(
                            f"metric field is not internally consistent. {cp.metric} != {metric} at {cpg.time}"
                        )
            # store each metric's groups sorted by timestamp
            obj._change_points[metric] = sorted(cpglist, key=lambda cpg: cpg.time)
        return obj

    def copy(self):
        """
        Copy constructor.

        Returns a deep copy of this object.
        """
        new_obj = ChangePointsByTime()
        new_obj._change_points = [
            cpg.copy() for cpg in sorted(self._change_points, key=lambda cpg: cpg.time)
        ]
        return new_obj

    def by_time(self):
        return self

    def by_metric(self):
        return self.pivot()

    def append(self, cpg: ChangePointGroup):
        if not isinstance(cpg, ChangePointGroup):
            raise TypeError("ChangePoints.append() takes as argument one ChangePointGroup.")

        if (not self._change_points) or cpg.time > self._change_points[-1].time:
            self._change_points.append(cpg)
        elif self._change_points and cpg.time == self._change_points[-1].time:
            for metric, cp in cpg.changes.items():
                if metric in self._change_points[-1].changes:
                    raise KeyError("Duplicate keys. Shouldn't happen.")
                self._change_points[-1].changes[metric] = cp
        else:
            # TODO: logging
            # print(self._change_points)
            # print(cpg)
            raise ValueError(
                "ChangePoints.append() can only be used such that time is monotonically increasing"
            )

    def extend(self, cps: list[ChangePointGroup]):
        errmsg = "ChangePoints.extend() takes as argument a list of ChangePointGroup objects."
        if not isinstance(cps, list):
            raise TypeError(errmsg)
        for obj in cps:
            if not isinstance(obj, ChangePointGroup):
                raise TypeError(errmsg)
            if (not self._change_points) or obj.time > self._change_points[-1].time:
                self._change_points.append(obj)
            else:
                raise ValueError(
                    "ChangePoints.extend() can only be used such that time is monotonically increasing"
                )

    def items(self):
        return self.pivot().items()

    def __iter__(self):
        return iter(self._change_points)

    def __len__(self):
        return len(self._change_points)

    def __getitem__(self, n):
        return self._change_points[n]

    def __contains__(self, metric):
        """
        True if this container holds at least one ChangePoint where metric==metric

        This makes more sense, and is more efficient, for ChangePointsByMetric class, but we provide
        the same functionality here for consistency.
        """
        return metric in self.metrics()

    def metrics(self) -> set:
        all_metrics = set()
        for row in self._change_points:
            all_metrics.update(row.metrics())
        return all_metrics

    def select_metrics(self, m: list[str] | str):
        """
        Get a new ChangePoints object holding only the given metric(s).

        If you think of a ChangePoints object as timestamps being rows, and
        the metrics being columns, then this returns a subset of the columns.

        Note: The internal data structure doesn't do anything to make this
        request efficient. This will loop over all ChangePointGroup s.
        Use ChangePointsByMetric if you need this to be fast.
        """
        if not isinstance(m, list):
            if not isinstance(m, str):
                raise TypeError(
                    "ChangePoints.select_metrics() takes as argument a str or a list of str."
                )
            m = [m]
        if not all(isinstance(metric, str) for metric in m):
            raise TypeError(
                "ChangePoints.select_metrics() takes as argument a str or a list of str."
            )
        for metric in m:
            if metric not in self:
                raise KeyError(metric)

        filtered = ChangePoints()
        for cpg in self._change_points:
            selected = cpg.select_metrics(m)
            if selected.changes:
                filtered.append(selected)
        return filtered

    def get_change_points_for_metric(self, m: str):
        single_metric = self.select_metrics(m)
        metric_change_points = []
        for cpg in single_metric._change_points:
            for metric, cp in cpg.changes.items():
                if cp.metric and cp.metric != metric:
                    raise ValueError(
                        f"metric field is not internally consistent. {cp.metric} != {metric} at {cpg.time}"
                    )
                metric_change_points.append(cp)
        return metric_change_points

    def at_timestamp(self, t: float):
        for cpg in self._change_points:
            if cpg.time == t:
                return cpg
            if abs(cpg.time - t) < 0.0001:
                return cpg
        raise LookupError(t)

    def at_commit(self, sha: str):
        for row in self:
            if row.attributes["commit"] == sha:
                return row
        raise LookupError(sha)

    def pivot(self):
        """
        Return the same object as ChangePointsByMetric.
        """
        by_metric = ChangePointsByMetric()

        for row in sorted(self._change_points, key=lambda cpg: cpg.time):
            assert isinstance(row, ChangePointGroup)
            # append() does the necessary shuffling into separate columns
            by_metric.append(row)
        return by_metric


class ChangePointsByTime(ChangePoints):
    """
    Implementation of ChangePoints class where the internal structure is ordered by time/commit.

    In fact, this is the default way, and therefore all of this class' implementation is already
    in its parent class ChangePoints. However, you can still create instances from this class
    to make it explicit that your code at that point explicitly wanted a collection of ChangePoints
    ordered by time.

    The pivot() method returns a new view holding the same ChangePoint objects, but ordered by metrics
    as the primary and optimized axis. The method by_metric() can be used for the same purpose. Use
    copy().pivot() for an isolated copy. The method by_time() is a no-op and returns self.
    """

    @classmethod
    def from_dict(cls, cps: dict):
        """
        A ChangePointsByTime is stored as a flat list of rows, not keyed by
        metric, so a dict has no meaningful representation here.
        """
        raise TypeError(
            "ChangePointsByTime doesn't accept a dict. Did you want ChangePointsByMetric.from_dict()?"
        )


class ChangePointsByMetric(ChangePoints):
    """
    Provides same interface as ChangePointsByTime, but internally stores with metric first.

    You can create empty instances of this class, or you can also use the factory method
    `ChangePoints.from_dict()` to get an instance of this type.

    The pivot() method returns a new view holding the same ChangePoint objects, but ordered by time
    as the primary and optimized axis. The method by_time() can be used for the same purpose. Use
    copy().pivot() for an isolated copy. The method by_metric() is a no-op and returns self.
    """

    def __init__(self):
        """
        The constructor only creates an empty container. To build one from
        existing data, use the explicit from_list() / from_dict() classmethods.
        from_list() is inherited from ChangePoints; append() shuffles each
        group's metrics into their own column.
        """
        self._change_points = {}

    # from_dict() is inherited from ChangePoints: it already builds and returns a
    # ChangePointsByMetric, which is exactly what we want here.

    def copy(self):
        """
        Copy constructor.

        Returns a deep copy of this object.
        """
        new_obj = ChangePointsByMetric()
        new_obj._change_points = {
            metric: [cpg.copy() for cpg in cpglist]
            for metric, cpglist in self._change_points.items()
        }
        return new_obj

    def pivot(self):
        """
        Pivot (metric,time) to (time,metric) so that we return ChangePointsByTime() objects
        """
        intermediate = []
        for metric, points in self._change_points.items():
            for cpg in sorted(points, key=lambda cpg: cpg.time):
                assert isinstance(cpg, ChangePointGroup)
                intermediate.append(cpg)
        cp_by_time = ChangePointsByTime()
        for cpg in sorted(intermediate, key=lambda cpg: cpg.time):
            cp_by_time.append(cpg.select_metrics(list(cpg.metrics())))
        return cp_by_time

    def append(self, cpg: ChangePointGroup):
        if not isinstance(cpg, ChangePointGroup):
            raise TypeError("ChangePoints.append() takes as argument one ChangePointGroup.")
        for metric in cpg.metrics():
            if metric not in self._change_points:
                self._change_points[metric] = []
            for metric1, cp in cpg.changes.items():
                if metric1 != cp.metric:
                    raise ValueError(
                        f"metric field is not internally consistent. {metric1} != {cp.metric} at {cpg.time}"
                    )
            if (not self._change_points[metric]) or cpg.time > self._change_points[metric][-1].time:
                self._change_points[metric].append(cpg.select_metrics(metric))
            else:
                raise ValueError(
                    "ChangePoints.extend() can only be used such that time is monotonically increasing"
                )

    def extend(self, cps: list[ChangePointGroup]):
        errmsg = "ChangePoints.extend() takes as argument a list of ChangePointGroup objects."
        if not isinstance(cps, list):
            raise TypeError(errmsg)
        for cpg in cps:
            if not isinstance(cpg, ChangePointGroup):
                raise TypeError(errmsg)
            for metric1, cp in cpg.changes.items():
                if metric1 != cp.metric:
                    raise ValueError(
                        f"metric field is not internally consistent. {metric1} != {cp.metric} at {cpg.time}"
                    )
                if metric1 not in self._change_points:
                    self._change_points[metric1] = []
                if (not self._change_points[metric1]) or cpg.time > self._change_points[metric1][
                    -1
                ].time:
                    self._change_points[metric1].append(cpg.select_metrics(metric1))
                else:
                    raise ValueError(
                        "ChangePoints.extend() can only be used such that time is monotonically increasing"
                    )

    def by_time(self):
        return self.pivot()

    def by_metric(self):
        return self

    def items(self):
        return self._change_points.items()

    def keys(self):
        return self._change_points.keys()

    def __iter__(self):
        return self.pivot().__iter__()

    def __len__(self):
        if not self._change_points:
            return 0
        return max([len(cpg) for metric, cpg in self._change_points.items()])

    def __getitem__(self, n):
        """
        Returns the same ChangePointGroup as (ChangePointsByTime)[n] would.

        Hence this calls pivot() and is slow.
        Alternatively please use .at_timestamp(), .at_commit() or .get_change_points_for_metric() instead.
        """
        return self.by_time()[n]

    def __setitem__(self, metric: str, cpglist: ChangePointGroup):
        self._change_points[metric] = cpglist

    def __contains__(self, metric):
        return metric in self._change_points

    def metrics(self):
        return set(self._change_points.keys())

    def select_metrics(self, m: list[str] | str):
        """
        Get a new ChangePoints object holding only the given metric(s).
        """
        if not isinstance(m, list):
            if not isinstance(m, str):
                raise TypeError(
                    "ChangePoints.select_metrics() takes as argument a str or a list of str."
                )
            m = [m]
        if not all(isinstance(metric, str) for metric in m):
            raise TypeError(
                "ChangePoints.select_metrics() takes as argument a str or a list of str."
            )

        filtered = ChangePointsByMetric()
        for metric in m:
            filtered._change_points[metric] = self._change_points[metric]
        return filtered

    def get_change_points_for_metric(self, m: str):
        single_metric = self.select_metrics(m)
        metric_change_points = []
        for metric1, cpglist in single_metric._change_points.items():
            for cpg in cpglist:
                for metric2, cp in cpg.changes.items():
                    if metric1 != metric2 or cp.metric and metric1 != cp.metric:
                        raise ValueError(
                            f"metric field is not internally consistent. {metric1} != {cp.metric} at {cpg.time}"
                        )
                    metric_change_points.append(cp)

        return metric_change_points

    def at_timestamp(self, t: float):
        """
        This is slow, please consider using ChangePointsByTime instead.
        """
        return self.pivot().at_timestamp(t)

    def at_commit(self, sha: str):
        """
        This is slow, please consider using ChangePointsByTime instead.
        """
        return self.pivot().at_commit(sha)


class SignificanceTester(Generic[GenericStats]):
    """Abstract class for significance tester"""

    def __init__(self, max_pvalue: float):
        self.max_pvalue = max_pvalue

    def compare(
        self, left: Sequence[SupportsFloat], right: Sequence[SupportsFloat], p: float = None
    ) -> GenericStats:
        if len(left) == 0 or len(right) == 0:
            raise ValueError
        return BaseStats.calculate(left, right, p)

    def get_sides(
        self,
        candidate: CandidateChangePoint,
        series: Sequence[SupportsFloat],
        intervals: List[slice],
    ) -> (Sequence, Sequence):
        """
        Computes properties of the change point if the Candidate Change Point based on the provided intervals.

        The method works in both steps of the algorithm:
        1. Split step:
           if the candidate is a new potential change point, i.e., its index is inside any interval, then
           we split the interval by the candidate's index to get left and right subseries.
        2. Merge step:
           if the candidate is an existing change point, i.e., it matches the end of two intervals, then
           it's a potential weak change point, and we don't need to split the intervals anymore (just take
           both intervals as left and right subseries).

        """
        for i, interval in enumerate(intervals):
            if interval.stop == candidate.index:
                # Merge step
                left_interval = interval
                right_interval = intervals[i + 1]
                break
            elif (interval.start is None or interval.start < candidate.index) and (
                interval.stop is None or candidate.index < interval.stop
            ):
                # Split step
                # Note: handles slices with omitted indexes:
                #
                #       array[0 : i] == array[:i] == array[slice(None, i)] == array[slice(0, i)],
                #       i.e., interval.start == None and interval.start == 0 are equivalent.
                #
                #       array[i: len(array)] == array[i:] == array[slice(i, None)] == array[slice(i, len(array))],
                #       i.e., interval.stop == None and interval.stop == len(array) are equivalent.
                left_interval = slice(interval.start, candidate.index)
                right_interval = slice(candidate.index, interval.stop)
                break
        else:
            raise ValueError(
                f"Candidate Change Point at index={candidate.index} doesn't correspond to any interval in {intervals}."
            )
        left = series[left_interval]
        right = series[right_interval]
        return left, right

    def get_intervals(self, change_points: List[ChangePoint[GenericStats]]) -> List[slice]:
        """Returns list of slices of the series. Change points must be sorted by index."""
        if not all(
            change_points[i].index <= change_points[i + 1].index
            for i in range(len(change_points) - 1)
        ):
            raise ValueError("Change points must be sorted by index")

        intervals = [
            slice(
                0 if i == 0 else change_points[i - 1].index,
                None if i == len(change_points) else change_points[i].index,
            )
            for i in range(len(change_points) + 1)
        ]
        return [interval for interval in intervals if interval.start != interval.stop]

    def is_significant(self, point: ChangePoint[GenericStats]) -> bool:
        """Compares ChangePoint to level of significance max_pvalue"""
        return point.stats.pvalue <= self.max_pvalue

    def change_point(
        self, candidate: CandidateChangePoint, series: NDArray, intervals: List[slice]
    ) -> ChangePoint[GenericStats]:
        """Computes stats for a change point candidate and wraps it into ChangePoint class"""
        ...


class Calculator:
    """Abstract class for calculator. Calculator provides an interface to get best change point candidate"""

    def __init__(self, series: NDArray):
        # Promote low-precision floats before calculating distances. Preserve
        # exact integer differences and any wider floating-point precision.
        series = np.asarray(series)
        if np.issubdtype(series.dtype, np.floating) and series.dtype.itemsize < 8:
            series = series.astype(np.float64)
        self.series = series

    def get_next_candidate(self, intervals: List[slice]) -> Optional[CandidateChangePoint]:
        """Returns list of existing change points to find next best change point candidate."""
        candidates = [
            self.get_candidate_change_point(interval=interval)
            for interval in intervals
            if len(self.series[interval]) > 1
        ]
        if not candidates:
            return
        candidate = max(candidates, key=lambda point: point.qhat)
        return candidate

    def get_candidate_change_point(self, interval: slice) -> CandidateChangePoint:
        """Given start and end indexes return best candidate for a change point.
        Note that start and end are indexes of the first and last element, i.e. a slice [start:end+1]."""
        ...
