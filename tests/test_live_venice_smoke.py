#!/usr/bin/env python3
"""
Tier 3 Live Venice API Catalog & Structured-JSON Smoke Test.

Automatically skipped when VENICE_API_KEY is absent (e.g. unauthenticated fork PRs).
When VENICE_API_KEY is set, verifies 100% of models in model_registry.json exist in
Venice's live production catalog and runs a ~$0.0002 structured-JSON canary check.
"""

import os
import sys
import unittest
import warnings
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "data" / "scripts"
CONFIG_DIR = REPO_ROOT / "data" / "config"
sys.path.insert(0, str(SCRIPTS_DIR))

import model_registry  # noqa: E402
import venice_model_scout  # noqa: E402


@unittest.skipUnless(bool(os.environ.get("VENICE_API_KEY")), "VENICE_API_KEY not set — skipping live Venice smoke tier")
class TestLiveVeniceSmoke(unittest.TestCase):
    def test_01_all_registered_models_exist_in_live_venice_catalog(self):
        """Verify every primary model is live/online and every role retains >=1 live fallback.
        Individual upstream fallback retirements emit a CI warning (preventing unrelated push/catalog
        failures) unless STRICT_LIVE_VENICE_FALLBACKS=1 is set (daily health audit / registry PRs).
        """
        api_key = os.environ["VENICE_API_KEY"]
        catalog = venice_model_scout.fetch_venice_catalog(api_key)
        self.assertGreater(len(catalog), 20, "Live Venice catalog unexpectedly small")

        reg = model_registry.load_registry(str(CONFIG_DIR / "model_registry.json"))
        audit = model_registry.audit_registry_against_catalog(reg, catalog)

        # Hard failure 1: Any primary model missing or offline breaks production immediately
        self.assertEqual(
            audit["missing_primaries"],
            [],
            f"Primary model(s) missing/offline in live Venice catalog: {audit['missing_primaries']}",
        )
        # Hard failure 2: Any role with ZERO live fallbacks loses failover resilience
        self.assertEqual(
            audit["roles_without_live_fallback"],
            [],
            f"Role(s) have ZERO live fallbacks remaining in Venice catalog: {audit['roles_without_live_fallback']}",
        )

        # Retired backup fallbacks: warn loudly (so daily auto-heal PR fixes them), hard-fail only in strict mode
        if audit["missing_fallbacks"]:
            msg = (
                f"Deprecated/offline Venice fallback model(s) detected: {audit['missing_fallbacks']}. "
                f"Run `python data/scripts/venice_model_scout.py --sync-deprecated --write-local` to auto-heal."
            )
            print(f"::warning title=Deprecated Venice Fallback Model(s)::{msg}")
            warnings.warn(msg, UserWarning)
            if os.environ.get("STRICT_LIVE_VENICE_FALLBACKS", "").strip() in ("1", "true", "yes"):
                self.fail(msg)

    def test_02_live_showrunner_structured_json_smoke(self):
        """Primary llm.showrunner model must pass live VØIDRIDE structured-JSON benchmark."""
        api_key = os.environ["VENICE_API_KEY"]
        reg = model_registry.load_registry(str(CONFIG_DIR / "model_registry.json"))
        primary_llm = reg["roles"]["llm.showrunner"]["primary"]
        res = venice_model_scout.benchmark_text_model(api_key, primary_llm, {})
        self.assertTrue(res.get("ok"), f"Live showrunner smoke failed: {res}")
        self.assertGreaterEqual(res.get("score", 0), 75)


if __name__ == "__main__":
    unittest.main()
