"""Второй чек: не терять свежий файл и добирать last4, если маска смазана."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bank.receipt import ReceiptParseResult  # noqa: E402
from completion.phase import _hint_card_from_session  # noqa: E402
from completion.proof import _list_new_media_files  # noqa: E402
from completion.session import (  # noqa: E402
    CompletionSession,
    DealCompletionState,
    SessionDeal,
)


def _touch(path: Path, *, age_sec: float, data: bytes = b"png") -> None:
    path.write_bytes(data)
    now = time.time()
    at = now - age_sec
    path.touch()
    import os

    os.utime(path, (at, at))


class ListNewMediaTests(unittest.TestCase):
    def test_keeps_file_slightly_older_than_watch(self) -> None:
        with TemporaryDirectory() as raw:
            folder = Path(raw)
            shot = folder / "second.png"
            since = time.time()
            _touch(shot, age_sec=2.0)
            found = _list_new_media_files(
                exts={".png"},
                folder=folder,
                since_ts=since,
            )
            self.assertEqual([p.name for p in found], ["second.png"])

    def test_skips_file_still_being_written(self) -> None:
        with TemporaryDirectory() as raw:
            folder = Path(raw)
            shot = folder / "fresh.png"
            _touch(shot, age_sec=0.05)
            found = _list_new_media_files(
                exts={".png"},
                folder=folder,
                since_ts=time.time() - 10,
            )
            self.assertEqual(found, [])


class HintCardTests(unittest.TestCase):
    def test_picks_only_waiting_last4(self) -> None:
        session = CompletionSession(
            deals=[
                SessionDeal(
                    index=1,
                    order_id="A",
                    account_digits="5375242043503063",
                    state=DealCompletionState.PROOF_MATCHED,
                ),
                SessionDeal(
                    index=2,
                    order_id="B",
                    account_digits="5375243010600478",
                    state=DealCompletionState.AWAITING_PROOF,
                ),
            ]
        )
        parsed = ReceiptParseResult(
            path=Path("/tmp/second.png"),
            recipient_card="",
            success=True,
            raw_text="Детали перевода\n0478\n1104.17",
            prefix_digits="",
            last4="",
        )
        hinted = _hint_card_from_session(session, parsed)
        self.assertTrue(hinted.recipient_card.endswith("0478"))

    def test_no_guess_when_two_last4(self) -> None:
        session = CompletionSession(
            deals=[
                SessionDeal(
                    index=1,
                    order_id="A",
                    account_digits="5375242043503063",
                    state=DealCompletionState.AWAITING_PROOF,
                ),
                SessionDeal(
                    index=2,
                    order_id="B",
                    account_digits="5375243010600478",
                    state=DealCompletionState.AWAITING_PROOF,
                ),
            ]
        )
        parsed = ReceiptParseResult(
            path=Path("/tmp/second.png"),
            recipient_card="",
            success=True,
            raw_text="3063 0478",
            prefix_digits="",
            last4="",
        )
        hinted = _hint_card_from_session(session, parsed)
        self.assertEqual(hinted.recipient_card, "")


if __name__ == "__main__":
    unittest.main()
