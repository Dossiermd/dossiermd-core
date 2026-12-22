"""Exercise search puts the best name match first."""

from tests.exercise_search_cases import assert_exercise_search_ranking


async def test_exercise_search_ranks_the_best_match_first(db_session):
    await assert_exercise_search_ranking(db_session)
