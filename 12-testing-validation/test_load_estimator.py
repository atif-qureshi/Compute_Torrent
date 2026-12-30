"""|R| = mean + standard deviation of real arrivals per session (Sun et al. 3.3.1)."""
import random
import statistics
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator/app"))
from load_estimator import WINDOWS, estimate_arrivals
from sun_optimizer import Server, suggest_request_target

NOW = 1_000_000.0


def job(age, seconds=10.0, status="completed", model="m", revision="r"):
    return dict(created_at=NOW - age, status=status, spec=dict(model_id=model, revision=revision),
                metrics=dict(distributed_generation_seconds=seconds) if status == "completed" else {})


class LoadEstimateTests(unittest.TestCase):
    def test_counts_arrivals_in_session_long_windows(self):
        # Sessions of 10 s; arrivals 5, 15, 16, 17 and 45 s ago.
        found = estimate_arrivals([job(a) for a in (45, 17, 16, 15, 5)], "m", "r", NOW)
        self.assertEqual(found["counts"], [0, 0, 3, 1])
        self.assertAlmostEqual(found["mean"], 1.0)
        self.assertAlmostEqual(found["standard_deviation"], round(statistics.pstdev([0, 0, 3, 1]), 4))
        self.assertEqual(found["mean_plus_deviation"], 3)

    def test_failed_requests_count_as_load_but_other_models_do_not(self):
        jobs = [job(35), job(5, status="failed"), job(5, model="other"), job(5, revision="old")]
        self.assertEqual(estimate_arrivals(jobs, "m", "r", NOW)["counts"], [0, 0, 1])

    def test_reports_missing_history_instead_of_guessing(self):
        self.assertIsNone(estimate_arrivals([], "m", "r", NOW)["counts"])
        self.assertIsNone(estimate_arrivals([job(100, status="failed")], "m", "r", NOW)["counts"])
        self.assertEqual(estimate_arrivals([job(20)], "m", "r", NOW)["source"], "history_shorter_than_three_sessions")

    def test_poisson_load_is_recovered_and_old_load_is_forgotten(self):
        rng, jobs, age = random.Random(7), [], 0.0
        while age < 1000:  # 0.4 requests/s with 10 s sessions: mean 4, deviation 2.
            age += rng.expovariate(.4)
            jobs.append(job(age))
        found = estimate_arrivals(jobs, "m", "r", NOW)
        self.assertEqual(found["windows"], WINDOWS)
        # Expected 4 + 2; thirty windows leave sampling noise around it.
        self.assertTrue(5 <= found["mean_plus_deviation"] <= 8, found)
        later = estimate_arrivals(jobs, "m", "r", NOW + 2000)
        self.assertEqual(later["mean_plus_deviation"], 1)

    def test_bound_19_caps_the_target(self):
        servers = [Server(n, 1000, 100, 10, .1, {"c": .01}) for n in "ab"]
        # floor((2000 - 100*(4+2)) / (10*(4+2))) = 23
        self.assertEqual(suggest_request_target(servers, 4, [100, 100]), 23)
        self.assertEqual(suggest_request_target(servers, 4, [1, 5]), 5)


if __name__ == "__main__":
    unittest.main()
