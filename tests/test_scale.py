"""Scale sample: reuse one segment k times (sequential each vs parallel par)
and assert the analysis-space growth behaviour plus small-k enumeration
agreement.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.scale import measure_k, run_scale_experiment  # noqa: E402


class SegmentReuseScaleTest(unittest.TestCase):
    def test_experiment_table_shape_and_enum_agreement(self) -> None:
        scale = run_scale_experiment(k_max=3, enum_k_max=2)
        rows = {(r["mode"], r["k"]): r for r in scale["rows"]}
        self.assertEqual(set(rows), {(m, k) for m in ("each", "par") for k in (1, 2, 3)})
        for (mode, k), row in rows.items():
            self.assertEqual(row["symbolic_paths"], 1)
            self.assertTrue(row["universal_verified"])
            # The shared single-use resource slot is consumed once per copy.
            self.assertEqual(row["universal_combo"]["once"]["slot"], k)
            self.assertEqual(row["distinct_scope_atoms"], 2 * k)
            self.assertGreater(row["machine_space"]["configs"], 0)
        for k in (1, 2):
            for mode in ("each", "par"):
                en = rows[(mode, k)]["enumeration"]
                self.assertFalse(en["truncated"])
                self.assertTrue(en["matches"], f"{mode} k={k} enum mismatch")

    def test_parallel_reuse_space_grows_faster_than_sequential(self) -> None:
        configs: dict[tuple[str, int], int] = {}
        transitions: dict[tuple[str, int], int] = {}
        for k in range(1, 6):
            for mode in ("each", "par"):
                row = measure_k(k, mode, run_enum=False)
                configs[(mode, k)] = row["machine_space"]["configs"]
                transitions[(mode, k)] = row["machine_space"]["transitions"]
                self.assertFalse(row["machine_space"].get("cap_hit"))
        # Both modes grow with k...
        self.assertGreater(configs[("par", 5)], configs[("par", 1)])
        self.assertGreaterEqual(configs[("each", 5)], configs[("each", 1)])
        # ...but parallel interleaving explores a much larger space than
        # sequential reuse at the same k.
        self.assertGreater(configs[("par", 5)], configs[("each", 5)])
        self.assertGreater(transitions[("par", 5)], transitions[("each", 5)])

    def test_enumeration_grid_explodes_with_reuse(self) -> None:
        k1 = measure_k(1, "par", run_enum=True)["enumeration"]["combos_tested"]
        k3 = measure_k(3, "par", run_enum=True)["enumeration"]["combos_tested"]
        # grid = 2^(2k scopes + 1 role) * (k+1 slot counts)
        self.assertEqual(k1, 2 ** 3 * 2)      # 8 * 2 = 16
        self.assertEqual(k3, 2 ** 7 * 4)      # 128 * 4 = 512
        self.assertGreater(k3, k1)


if __name__ == "__main__":
    unittest.main()
