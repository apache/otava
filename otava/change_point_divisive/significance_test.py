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

from dataclasses import dataclass, replace
from typing import List, Optional, Sequence, SupportsFloat, Type

import numpy as np
from numpy.typing import NDArray
from scipy.stats import ttest_ind_from_stats

from otava.change_point_divisive.base import (
    BaseStats,
    Calculator,
    CandidateChangePoint,
    ChangePoint,
    SignificanceTester,
)


@dataclass
class PermutationStats(BaseStats):
    '''Statistics for permutation significance test'''
    permuted_qhats: NDArray
    extreme_qhat_perm: int
    n_perm: int

    def copy(self):
        c = replace(self)
        c.permuted_qhats = self.permuted_qhats.copy()
        return c

    def to_json(self):
        obj = super().to_json()
        obj["permuted_qhats"] = self.permuted_qhats
        obj["extreme_qhat_perm"] = self.extreme_qhat_perm
        obj["n_perm"] = self.n_perm
        return obj


@dataclass
class TTestStats(BaseStats):
    """
    Statistics related to the calculation of a two-sided Student's T-test.

    Note that p-value is already in BaseStats.
    """
    tstatistic: float = 0.0
    degrees_of_freedom: int = 0

    def copy(self):
        # replace() preserves the subclass
        return replace(self)

    def to_json(self):
        obj = super().to_json()
        obj["tstatistic"] = self.tstatistic
        obj["degrees_of_freedom"] = self.degrees_of_freedom
        return obj


class PermutationsSignificanceTester(SignificanceTester):
    def __init__(self, max_pvalue: float, permutations: int, calculator: Type[Calculator], seed: Optional[int]):
        '''max_pvalue - significance level
        permutations - number of permutations to run to test significance
        calculator - Calculator class to perform permutations (and compute new qhat value)
        '''
        super().__init__(max_pvalue)
        self.permutations = permutations
        self.calculator = calculator
        self.seed = seed
        self.rng = np.random.default_rng(seed)

    def change_point(self, candidate: CandidateChangePoint, series: NDArray, intervals: List[slice]) -> ChangePoint[PermutationStats]:
        """Perform permutation test within candidate cluster.

        Raises ValueError for nonfinite observed or permuted change-point scores.
        """
        error_message = (
            "Permutation significance requires finite change-point scores; "
            "ensure all observations are finite and rescale their magnitudes."
        )
        if not np.isfinite(candidate.qhat):
            raise ValueError(error_message)

        # 1. Find permutated Qhats
        qhats = np.empty(self.permutations)
        for i in range(self.permutations):
            # Permute points within each interval (cluster)
            rand_series = series.copy()
            for interval in intervals:
                seg = rand_series[interval]
                self.rng.shuffle(seg)
            rand_calc = self.calculator(rand_series)
            rand_candidate = rand_calc.get_next_candidate(intervals)
            try:
                with np.errstate(over='raise', invalid='raise'):
                    qhats[i] = rand_candidate.qhat
            except FloatingPointError as error:
                raise ValueError(error_message) from error
            if not np.isfinite(qhats[i]):
                raise ValueError(error_message)

        # 2. Estimate p-value
        extreme_qhat_perm = np.sum(qhats >= candidate.qhat)
        pval = extreme_qhat_perm / (self.permutations + 1)

        # 3. Add general statistics together with the above
        left, right = self.get_sides(candidate, series, intervals)
        generic_stats = self.compare(left, right, pval)

        stats = PermutationStats(
            pvalue=pval,
            permuted_qhats=qhats,
            extreme_qhat_perm=extreme_qhat_perm,
            n_perm=self.permutations,
            mean_1=generic_stats.mean_1,
            mean_2=generic_stats.mean_2,
            std_1=generic_stats.std_1,
            std_2=generic_stats.std_2,
        )
        return ChangePoint.from_candidate(candidate, stats)


class TTestSignificanceTester(SignificanceTester):
    """
    Uses two-sided Student's T-test to decide if a candidate change point
    splits the series into pieces that are significantly different from each other.
    This test is good if the data between the change points have normal distribution.
    It works well even with tiny numbers of points (<10).
    """

    def compare(self, left: Sequence[SupportsFloat], right: Sequence[SupportsFloat]) -> TTestStats:
        # defaults
        p = 1.0
        t = 0.0

        base_stats = super().compare(left, right)
        n_1, n_2 = len(left), len(right)
        df = n_1 + n_2 - 2
        # While "degrees of freedom" is a parameter that is here coming out of the use of T-Test,
        # this is actually the same requirement as can be expressed more intuitively as:
        # We need at least 3 data points to find a statistically significant change point.
        # This is because if we had only 2 points, they can be either equal or different, but if they
        # are different, we have no context for how different they have to be to be statistically significant.
        if df > 0:
            (t, p) = ttest_ind_from_stats(
                base_stats.mean_1, base_stats.std_1, n_1,
                base_stats.mean_2, base_stats.std_2, n_2,
                equal_var=True, alternative="two-sided",
            )

        return TTestStats(pvalue=p, mean_1=base_stats.mean_1, mean_2=base_stats.mean_2, std_1=base_stats.std_1, std_2=base_stats.std_2, tstatistic=t, degrees_of_freedom=df)

    def change_point(
        self,
        candidate: CandidateChangePoint,
        series: Sequence[SupportsFloat],
        intervals: List[slice],
    ) -> ChangePoint[TTestStats]:
        left, right = self.get_sides(candidate, series, intervals)
        stats = self.compare(left, right)
        return ChangePoint.from_candidate(candidate, stats)
