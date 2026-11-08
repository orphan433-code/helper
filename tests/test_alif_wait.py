"""Alif: отдельный банк цикла и очередь без чека."""

from __future__ import annotations

import unittest

from completion.alif_wait import (
    clear_waiting,
    drop_waiting,
    get_waiting,
    list_waiting,
    park_waiting,
    split_proof_files,
    waiting_needs_video,
)
from core.deals_ui_local import overlay_alif_cfg
from core.payout_bank import is_alif, reset_payout_bank, set_payout_bank
from pipeline.runner import want_receipts_after_bank


class PayoutBankTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_payout_bank("activ")

    def test_default_is_activ(self) -> None:
        self.assertFalse(is_alif())

    def test_alif_token_resets(self) -> None:
        token = set_payout_bank("alif")
        self.assertTrue(is_alif())
        reset_payout_bank(token)
        self.assertFalse(is_alif())


class DryStopOneDealTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_payout_bank("activ")

    def test_alif_keeps_ui_limit(self) -> None:
        from core.deals_ui_local import dry_stop_limits_to_one_deal
        from unittest.mock import patch

        token = set_payout_bank("alif")
        try:
            with patch("core.deals_ui_local.pipeline_ui_dry_stop", return_value=True):
                self.assertFalse(dry_stop_limits_to_one_deal())
        finally:
            reset_payout_bank(token)

    def test_activ_eze_test_caps_one(self) -> None:
        from core.deals_ui_local import dry_stop_limits_to_one_deal
        from unittest.mock import patch

        with patch("core.deals_ui_local.pipeline_ui_dry_stop", return_value=True):
            self.assertTrue(dry_stop_limits_to_one_deal())


class AlifCfgTests(unittest.TestCase):
    def test_overlay_does_not_mutate_source(self) -> None:
        src = {
            "pipeline": {"max_deals_per_run": 3},
            "validation": {"allow_visa": False, "min_amount": 10},
            "api_flow": {},
        }
        out = overlay_alif_cfg(src)
        self.assertEqual(src["pipeline"]["max_deals_per_run"], 3)
        self.assertIsInstance(out["pipeline"]["max_deals_per_run"], int)
        self.assertNotEqual(id(out), id(src))


class AlifWaitingTests(unittest.TestCase):
    def tearDown(self) -> None:
        drop_waiting("TEST-ALIF-1")

    def test_park_and_drop(self) -> None:
        park_waiting(
            {
                "order_id": "TEST-ALIF-1",
                "task_id": "uuid",
                "card": "*1111",
                "holder_name": "TEST",
                "amount_tjs": "1.00",
            }
        )
        row = get_waiting("TEST-ALIF-1")
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["card"], "*1111")
        self.assertIsNotNone(row.get("parked_at"))
        self.assertIsNotNone(drop_waiting("TEST-ALIF-1"))
        self.assertIsNone(get_waiting("TEST-ALIF-1"))

    def test_clear_waiting_drops_rows(self) -> None:
        park_waiting({"order_id": "TEST-ALIF-1", "card": "*1111"})
        self.assertTrue(list_waiting())
        clear_waiting()
        self.assertEqual(list_waiting(), [])

    def test_split_shot_and_video_by_ext(self) -> None:
        self.assertEqual(split_proof_files([("чек.HEIC", "")]), (0, -1))
        self.assertEqual(
            split_proof_files([("rec.MOV", ""), ("shot.jpg", "")]),
            (1, 0),
        )
        self.assertEqual(
            split_proof_files([("clip.3gp", ""), ("a.png", "")]),
            (1, 0),
        )
        self.assertIsInstance(split_proof_files([("a.pdf", "")]), str)
        self.assertIsInstance(split_proof_files([("a.png", ""), ("b.png", "")]), str)
        self.assertIsInstance(split_proof_files([("a.mp4", "")]), str)

    def test_eze_waiting_does_not_need_video(self) -> None:
        self.assertFalse(
            waiting_needs_video(
                {"needs_video": True, "service": "eze", "amount_usdt": 564}
            )
        )
        self.assertFalse(
            waiting_needs_video(
                {"needs_video": True, "ledger": {"source": "eze_ocr"}}
            )
        )
        self.assertTrue(
            waiting_needs_video({"needs_video": True, "service": "hz"})
        )
        self.assertFalse(
            waiting_needs_video({"needs_video": False, "service": "hz"})
        )


class ReceiptsAfterBankTests(unittest.TestCase):
    def test_eze_dry_stop_skips_only_if_unpaid(self) -> None:
        skip, msg = want_receipts_after_bank(
            enabled=True, eze=True, dry_stop=True, api_skip=False, paid=False
        )
        self.assertFalse(skip)
        self.assertIn("тест до SMS", msg)

    def test_eze_alif_paid_still_loads_receipts(self) -> None:
        run, msg = want_receipts_after_bank(
            enabled=True, eze=True, dry_stop=True, api_skip=False, paid=True
        )
        self.assertTrue(run)
        self.assertIn("чеки как HZ", msg)
