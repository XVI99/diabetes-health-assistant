"""No-network stream-close regressions exercise the real shared capacity gate."""

import asyncio

import pytest

from scripts.experiment_gateway_cleanup import CASES, cleanup_case


@pytest.mark.parametrize("case", CASES)
def test_stream_cleanup_cannot_hold_capacity_or_replace_original_outcome(case):
    result = asyncio.run(cleanup_case(case))
    assert all(result["checks"].values()), result
