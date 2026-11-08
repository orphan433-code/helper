"""Оплата в приложении Alif. Activ сюда не заходит.

После сверки: модалка → «Оплатить». «На главную» жмём если видна, иначе
всё равно идём ждать чек: платёж у Alif может уйти с задержкой.
"""

from __future__ import annotations

import re
import time

from bank.form import (
    BankFormError,
    TransferFormData,
    find_expected_credit_amount_anywhere,
    format_tjs_input,
)
from bank.nav import BankNavError, wait_for_label
from bank.screen import scan_screen
from core.config import bank_settings
from core.logkit import info
from device.clicker import input_field_text, tap_after_ocr
from device.input_device import ime_done
from device.ocr import OcrHit

# True: после сверки карты и USD сами ждём «Оплатить» и жмём её.
# Если dry_stop — сначала модалка в UI (Дальше / Отменить).
ALIF_TAP_PAY = True


class AlifPayConfirm(Exception):
    """Сверка ок. Ждём Дальше/Отменить в UI, потом жмём «Оплатить» или нет."""

_FIELD_DY = 48.0


_LOOKALIKE = str.maketrans(
    {
        "h": "н",
        "a": "а",
        "e": "е",
        "o": "о",
        "p": "р",
        "c": "с",
        "y": "у",
        "k": "к",
        "t": "т",
        "x": "х",
        "m": "м",
        "r": "р",
        "u": "у",
    }
)


def _fold(text: str) -> str:
    return (text or "").casefold().translate(_LOOKALIKE)


_HINT_MARKERS = (
    "укаж",
    "латиниц",
    "паспорт",
    "отклон",
    "получател",
    "данн",
    "иначе",
    "перевод",
)
_NOT_A_NAME = {
    "visa",
    "usd",
    "tjs",
    "alif",
    "sms",
    "ok",
    "mc",
    "mastercard",
    "карта",
    "сумма",
    "оплатить",
    "продолжить",
    "как",
    "его",
    "ее",
    "её",
    "для",
    "или",
    "при",
    "без",
    "все",
    "это",
    "the",
    "and",
    "for",
    "not",
    "you",
    "fio",
    "фио",
}


def _letters_only(text: str) -> str:
    return re.sub(r"[^a-zа-яё]", "", (text or "").casefold().replace("ё", "е"))


def _filled_name(text: str) -> str:
    """Текст в поле имени. Подпись «Имя» и подсказка паспорта — не значение."""
    raw = " ".join((text or "").split())
    if not raw:
        return ""
    folded = raw.casefold()
    if any(mark in folded for mark in _HINT_MARKERS):
        return ""
    key = _fold(raw).strip(" .:•*")
    if key in {"имя", "фамилия", "продолжить"} or key in _NOT_A_NAME:
        return ""
    letters = re.sub(r"[^A-Za-zА-Яа-яЁё]", "", raw)
    if len(letters) < 3:
        return ""
    return raw


def _name_already_there(seen: str, expected: str) -> bool:
    """Поле уже с нужным именем. Чужой OCR-мусор — не повод пропускать ввод."""
    a = _letters_only(seen)
    b = _letters_only(expected)
    if len(a) < 3 or len(b) < 2:
        return False
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    if len(a) >= 4 and b[:4] in a:
        return True
    return len(set(a) & set(b)) >= min(4, len(b))


def _alif_keep_name_fields(
    seen_first: str,
    seen_last: str,
    first: str,
    last: str,
) -> tuple[bool, bool]:
    """Не переписывать, если оба слова уже на экране — порядок Имя/Фамилия любой."""
    blob = f"{seen_first} {seen_last}"
    if _name_already_there(blob, first) and _name_already_there(blob, last):
        return True, True
    keep_first = _name_already_there(seen_first, first) or _name_already_there(
        seen_first, last
    )
    keep_last = _name_already_there(seen_last, last) or _name_already_there(
        seen_last, first
    )
    return keep_first, keep_last


def _name_label(hits: list[OcrHit], word: str) -> OcrHit | None:
    """«Имя» / «Фамилия»: целиком или «Имя JOHN» в одном боксе."""
    needle = _fold(word)
    exact: list[OcrHit] = []
    merged: list[OcrHit] = []
    for hit in hits:
        folded = _fold(hit.text).strip(" .:•*")
        if folded == needle:
            exact.append(hit)
        elif folded.startswith(needle) and _rest_after_label(hit.text, word):
            merged.append(hit)
    pool = exact or merged
    if not pool:
        return None
    return min(pool, key=lambda hit: hit.y)


def _rest_after_label(text: str, word: str) -> str:
    parts = (text or "").split(None, 1)
    if not parts:
        return ""
    if _fold(parts[0]).strip(" .:•*") != _fold(word):
        return ""
    if len(parts) < 2:
        return ""
    return _filled_name(parts[1])


def _field_until(label: OcrHit, next_label: OcrHit | None) -> float:
    span = max(float(label.height or 16), 16.0) * 5
    if next_label is not None and next_label.y > label.y:
        return min(next_label.y, label.y + span + 24)
    return label.y + span


def _value_near_label(
    hits: list[OcrHit],
    label: OcrHit,
    y_end: float,
    word: str,
) -> str:
    """Значение справа в той же строке или сразу под подписью."""
    own = _rest_after_label(label.text, word)
    if own:
        return own
    line = max(float(label.height or 16), 16.0)
    parts: list[str] = []
    for hit in sorted(hits, key=lambda item: (item.y, item.x)):
        if hit is label:
            continue
        token = _filled_name(hit.text) or _rest_after_label(hit.text, word)
        if not token:
            continue
        same_row = (
            abs(hit.y - label.y) <= line * 0.8
            and hit.x >= label.x + max(float(label.width or 0), 40)
        )
        below = label.y + 6 < hit.y < y_end - 4
        if same_row or below:
            parts.append(token)
    return " ".join(parts)


def existing_recipient_names(hits: list[OcrHit]) -> tuple[str, str]:
    """Что уже стоит в «Имя» и «Фамилия». Пустая строка — поле пустое."""
    first_label = _name_label(hits, "имя")
    last_label = _name_label(hits, "фамилия")
    cont = _name_label(hits, "продолжить")
    first = ""
    last = ""
    if first_label is not None:
        first = _value_near_label(
            hits, first_label, _field_until(first_label, last_label), "имя"
        )
    if last_label is not None:
        last = _value_near_label(
            hits, last_label, _field_until(last_label, cont), "фамилия"
        )
    return first, last


def split_alif_name(raw: str) -> tuple[str, str]:
    """Два поля, порядок не важен. Одно слово кладём в оба. Третье отсекаем."""
    parts = [part for part in (raw or "").split() if part]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], parts[0]
    return parts[0], parts[1]


def _timeout() -> float:
    return float(bank_settings().get("form_timeout_sec", 30))


def _find_phrase(hits: list[OcrHit], phrase: str) -> OcrHit | None:
    """Фраза в одном боксе или двумя соседними словами («На» + «карту»)."""
    needle = _fold(phrase).strip()
    compact = needle.replace(" ", "")
    for hit in hits:
        hay = _fold(hit.text)
        if needle in hay or (compact and compact in hay.replace(" ", "")):
            return hit

    words = needle.split()
    if len(words) != 2:
        return None
    first, second = words
    for left in hits:
        if _fold(left.text).strip() != first:
            continue
        for right in hits:
            if right is left or _fold(right.text).strip() != second:
                continue
            line = max(left.height, right.height, 16.0)
            same_row = abs(left.y - right.y) <= line and 0 <= (right.x - left.x) <= line * 6
            stacked = (
                abs(left.x - right.x) <= max(left.width, right.width, line * 3)
                and 0 < (right.y - left.y) <= line * 4
            )
            if not same_row and not stacked:
                continue
            return OcrHit(
                text=phrase,
                confidence=min(left.confidence, right.confidence),
                x=(left.x + right.x) / 2,
                y=(left.y + right.y) / 2,
                width=max(left.width, right.width),
                height=abs(right.y - left.y) + max(left.height, right.height),
            )
    return None


def _find_card_tile(hits: list[OcrHit]) -> OcrHit | None:
    """Плитка «На карту». OCR часто не видит «На» и оставляет одно слово «карту».

    «Все карты» и «На Alif» — другие плитки, их не берём.
    """
    for hit in hits:
        if _fold(hit.text).strip(" .…") == "карту":
            return hit
    return _find_phrase(hits, "На карту")


def _bottom_tab(
    hits: list[OcrHit],
    region: tuple[int, int, int, int],
    label: str,
) -> OcrHit | None:
    _left, top, _width, height = region
    floor = top + height * 0.78
    needle = _fold(label)
    for hit in hits:
        if hit.y < floor:
            continue
        if needle in _fold(hit.text):
            return hit
    return None


def _ocr_preview(hits: list[OcrHit]) -> str:
    parts: list[str] = []
    for hit in sorted(hits, key=lambda item: (round(item.y / 16), item.x)):
        text = " ".join(hit.text.split())
        if not text or sum(ch.isdigit() for ch in text) >= 6:
            continue
        if text not in parts:
            parts.append(text)
        if len(parts) >= 40:
            break
    return ", ".join(parts) if parts else "пусто"


def _scan(region: tuple[int, int, int, int], *, low: bool) -> list[OcrHit]:
    if not low:
        return scan_screen(region)
    from device.ocr import run_ocr
    from device.screenshot import take_screenshot

    return run_ocr(
        take_screenshot(region=region),
        region=region,
        confidence_min=0.12,
    )


def _open_card_transfer(
    region: tuple[int, int, int, int],
    *,
    verbose: bool,
) -> None:
    """Плитка «На карту». Если её нет — вкладка «Главный», потом снова плитка."""
    deadline = time.monotonic() + _timeout()
    tried_home = False
    last: list[OcrHit] = []
    while time.monotonic() < deadline:
        for low in (False, True):
            last = _scan(region, low=low)
            if _find_phrase(last, "Номер карты получателя") is not None:
                info("Alif: уже экран номера карты")
                return
            hit = _find_card_tile(last)
            if hit is not None:
                tap_after_ocr(hit.x, hit.y, verbose=verbose, label="На карту")
                return
        if not tried_home:
            tried_home = True
            tab = _bottom_tab(last, region, "Главный")
            if tab is not None:
                info("Alif: «На карту» не видно, открываю «Главный»")
                tap_after_ocr(tab.x, tab.y, verbose=verbose, label="Главный")
                time.sleep(0.7)
                continue
        time.sleep(0.35)

    raise BankFormError(
        f"Не найдено «На карту». На экране: {_ocr_preview(last)}"
    )


def _tap(
    labels: str | list[str],
    region: tuple[int, int, int, int],
    *,
    dy: float = 0.0,
    verbose: bool = True,
) -> OcrHit:
    hit = wait_for_label(
        labels,
        region=region,
        timeout_sec=_timeout(),
        partial=True,
        verbose=verbose,
    )
    tap_after_ocr(hit.x, hit.y + dy, verbose=verbose, label=hit.text)
    return hit


def _type(value: str, *, method: str, label: str, verbose: bool) -> None:
    shown = value
    if label == "карта" and len(value) >= 4:
        shown = f"*{value[-4:]} ({len(value)} цифр)"
    if verbose:
        print(f"[INFO] Alif ввод {label}: {shown}")
    if method == "digits":
        from device.adb import type_digits_burst

        # 20 мс на телефоне между цифрами. Один adb на всю строку.
        type_digits_burst(value, gap_sec=0.02)
        gap = 0.05
    else:
        input_field_text(value, method=method, clear=False)
        gap = float(bank_settings().get("form_after_type_sec", 0.3))
    if gap > 0:
        time.sleep(gap)


def _wait_screen(
    labels: list[str],
    region: tuple[int, int, int, int],
    *,
    verbose: bool,
) -> OcrHit:
    try:
        return wait_for_label(
            labels,
            region=region,
            timeout_sec=_timeout(),
            partial=True,
            verbose=verbose,
        )
    except BankNavError as exc:
        raise BankFormError(str(exc)) from exc


def _screen_digits(hits: list[OcrHit]) -> str:
    ordered = sorted(hits, key=lambda hit: (round(hit.y / 12), hit.x))
    return re.sub(r"\D", "", "".join(hit.text for hit in ordered))


def _has_visa(text: str) -> bool:
    raw = (text or "").casefold()
    return "visa" in raw or "виза" in _fold(text)


def _short_label(hits: list[OcrHit], needle: str) -> OcrHit | None:
    found = [
        hit
        for hit in hits
        if needle in _fold(hit.text).strip(" .:")
        and len(hit.text) <= 16
    ]
    if not found:
        return None
    return min(found, key=lambda hit: hit.x)


def find_visa_pay_account(hits: list[OcrHit]) -> OcrHit | None:
    """Счёт Visa справа от «Моби» и «Бонус». Gold, Platinum и прочие — один блок."""
    mobi = _short_label(hits, "моби")
    bonus = _short_label(hits, "бонус")
    anchor = bonus or mobi
    visas = [hit for hit in hits if _has_visa(hit.text)]
    if not visas:
        return None
    if anchor is not None:
        row = [
            hit
            for hit in visas
            if hit.x > anchor.x + 8 and abs(hit.y - anchor.y) <= 120
        ]
        if row:
            return min(row, key=lambda hit: hit.x)
    return min(visas, key=lambda hit: (hit.y, hit.x))


def _find_amount_label(hits: list[OcrHit]) -> OcrHit | None:
    """Поле «Сумма» сверху, не строка «Сумма 0 с.» в блоке курса."""
    exact = [hit for hit in hits if hit.text.strip().lower() == "сумма"]
    if exact:
        return min(exact, key=lambda hit: hit.y)
    for hit in sorted(hits, key=lambda item: item.y):
        hay = hit.text.lower()
        if "сумма" not in hay:
            continue
        if any(skip in hay for skip in ("зачисл", "списан", "итого", "конверт")):
            continue
        return hit
    return None


_AMOUNT_RE = re.compile(
    r"\d{1,3}(?:[ \u00a0\u202f.]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
)
_CURRENCY_RE = re.compile(r"(?:^|\s)(?:с\.?|tjs|сомон\w*)(?:\s|$)")


def _amount_tokens(text: str) -> list[float]:
    values: list[float] = []
    for match in _AMOUNT_RE.finditer(text):
        raw = (
            match.group(0)
            .replace("\u00a0", "")
            .replace("\u202f", "")
            .replace(" ", "")
        )
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", raw):
            values.append(float(raw.replace(".", "").replace(",", ".")))
            continue
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
            values.append(float(raw.replace(".", "")))
            continue
        if "," in raw and "." not in raw:
            values.append(float(raw.replace(",", ".")))
            continue
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


def _close_to_expected(actual: float, expected: float, tolerance: float) -> bool:
    from bank.form import _reconcile_eur_ocr

    got = _reconcile_eur_ocr(actual, expected, tolerance)
    if abs(got - expected) <= max(tolerance, 0.011):
        return True
    # «7811» вместо «7811,09» — копейки не прочитались.
    if float(int(actual)) == actual and abs(actual - expected) < 0.2:
        return True
    return False


def _row_is_somoni(text: str) -> bool:
    folded = _fold(text)
    if any(skip in folded for skip in ("комис", "итого", "%")):
        return False
    return _CURRENCY_RE.search(folded) is not None or "сумм" in folded


def _confirm_has_somoni(
    hits: list[OcrHit],
    expected: float,
    tolerance: float,
) -> bool:
    """Строка введённых сомони. Комиссию и «Итого» не считаем.

    «7 811,09 с.» OCR режет на куски, «с» пишет латиницей, тысячи — точкой.
    """
    if expected <= 0:
        return False
    seen: list[float] = []
    for hit in hits:
        if any(abs(hit.y - y) <= 8 for y in seen):
            continue
        seen.append(hit.y)
        near = [item for item in hits if abs(item.y - hit.y) <= 40]
        row = " ".join(item.text for item in sorted(near, key=lambda item: item.x))
        if not _row_is_somoni(row):
            continue
        for value in _amount_tokens(row):
            if _close_to_expected(value, expected, tolerance):
                return True
    return False


def _amount_preview(hits: list[OcrHit]) -> str:
    parts: list[str] = []
    for hit in sorted(hits, key=lambda item: (item.y, item.x)):
        text = " ".join(hit.text.split())
        if not re.search(r"\d", text):
            continue
        if sum(ch.isdigit() for ch in text) >= 8:
            continue
        if text not in parts:
            parts.append(text)
        if len(parts) >= 8:
            break
    return ", ".join(parts) if parts else "чисел не вижу"


def _verify_confirm(
    hits: list[OcrHit],
    data: TransferFormData,
) -> None:
    """Экран «Оплатить»: карта и сумма к зачислению. Имя здесь не сверяем."""
    account = re.sub(r"\D", "", data.account)
    digits = _screen_digits(hits)
    if len(account) >= 8 and account not in digits:
        if not (account[:4] in digits and account[-4:] in digits):
            raise BankFormError(
                f"На подтверждении нет карты *{account[-4:]}"
            )

    tolerance = float(bank_settings().get("eur_verify_tolerance", 0.01))
    if data.amount_usd is None or data.amount_usd <= 0:
        raise BankFormError(
            "Alif: в сделке нет USD, сверку долларов не пропускаем"
        )

    found = find_expected_credit_amount_anywhere(
        hits,
        data.amount_usd,
        "USD",
        tolerance,
    )
    if found is None:
        raise BankFormError(
            f"На подтверждении нет {data.amount_usd:g} USD "
            f"(Сумма к зачислению). На экране: {_amount_preview(hits)}"
        )
    info(f"Alif сверка USD: {found:g} ≈ {data.amount_usd:g}")


def _find_alif_home(
    hits: list[OcrHit],
    region: tuple[int, int, int, int],
) -> OcrHit | None:
    """Кнопка «На главную» после оплаты. Вкладку «Главный» не берём.

    Пока на экране «Подтвердите» — это ещё не успех, даже если OCR
    зацепил похожее слово.
    """
    folded = [_fold(hit.text) for hit in hits]
    if any("подтверд" in text for text in folded):
        return None
    _left, top, _width, height = region
    floor = top + height * 0.45
    found = [hit for hit in hits if "главную" in _fold(hit.text)]
    if not found:
        return None
    low = [hit for hit in found if hit.y >= floor]
    return max(low or found, key=lambda hit: hit.y)


def _payment_left_the_form(hits: list[OcrHit]) -> bool:
    blob = " ".join(_fold(hit.text) for hit in hits)
    return "отправлен" in blob or "исполнен" in blob or "главную" in blob


def alif_should_tap_pay(*, dry_stop: bool | None = None) -> bool:
    """True — после OCR сразу «Оплатить». Модалка UI выкл."""
    _ = dry_stop
    return True


def format_alif_pay_prompt(
    data: TransferFormData,
    *,
    order_id: str = "",
    fiat_amt: float = 0.0,
    fiat_cur: str = "",
    usdt: float = 0.0,
) -> str:
    """Текст модалки сверки: кому, карта, I give, Alif USD."""
    last4 = data.account[-4:] if len(data.account) >= 4 else "????"
    usd = float(data.amount_usd or 0)
    tjs = float(data.amount_tjs or 0)
    vvod = alif_amount_text(data)
    unit = "USD" if alif_types_usd() else "TJS"
    fiat_code = (fiat_cur or data.fiat_currency or "").strip().upper()
    lines = [
        "Alif сверка:",
        f"Кому: {data.holder_name}",
        f"Карта: *{last4}",
        f"Ввод: {vvod} {unit}",
        f"I give: {usd:.2f} USD",
        f"Alif USD: {tjs:.2f} TJS",
    ]
    if fiat_amt > 0 and fiat_code:
        lines.append(f"Список: {fiat_amt:g} {fiat_code}")
    if usdt > 0:
        lines.append(f"USDT: {usdt:g}")
    if order_id:
        lines.append(f"Сделка: {order_id}")
    return "\n".join(lines)


def finish_alif_pay(*, verbose: bool = True) -> None:
    """После «Дальше» в UI: жмём «Оплатить» и идём к чекам."""
    from core.config import capture_region_or_raise

    region = capture_region_or_raise()
    _tap_pay(region, verbose=verbose)
    _wait_home_after_pay(region, verbose=verbose)


def _tap_pay(
    region: tuple[int, int, int, int],
    *,
    verbose: bool,
) -> None:
    info("Alif: жду «Оплатить»")
    _tap(["Оплатить"], region, verbose=verbose)


def _save_alif_success_shot() -> None:
    try:
        from completion.proof import save_success_proof_before_home

        save_success_proof_before_home()
    except Exception as exc:
        info(f"Alif: скрин успеха не сохранился: {exc}")


def _wait_home_after_pay(
    region: tuple[int, int, int, int],
    *,
    verbose: bool,
) -> None:
    """Жмём «На главную», если видна. Иначе не блокируем чеки и не отменяем."""
    wait_sec = max(20.0, float(bank_settings().get("success_timeout_sec", 60)))
    deadline = time.monotonic() + wait_sec
    sent_at: float | None = None
    btn: OcrHit | None = None
    while time.monotonic() < deadline:
        hits = scan_screen(region)
        if _payment_left_the_form(hits) and sent_at is None:
            sent_at = time.monotonic()
        btn = _find_alif_home(hits, region)
        if btn is not None:
            break
        if sent_at is not None and time.monotonic() - sent_at >= 8.0:
            info("Alif: платёж ушёл, «На главную» нет — идём ждать чек")
            _save_alif_success_shot()
            return
        time.sleep(0.5)
    else:
        if sent_at is not None:
            info("Alif: платёж ушёл, «На главную» нет — идём ждать чек")
            _save_alif_success_shot()
        else:
            info(
                "Alif: экран после «Оплатить» не распознан — "
                "всё равно ждём чек, не отменяем"
            )
        return

    _save_alif_success_shot()
    refreshed = _find_alif_home(scan_screen(region), region)
    if refreshed is not None:
        btn = refreshed
    tap_after_ocr(btn.x, btn.y, verbose=verbose, label="На главную")
    info("Alif: на главной. Дальше ждём чек")


def _finish_after_pay(
    region: tuple[int, int, int, int],
    *,
    data: TransferFormData,
    verbose: bool,
) -> None:
    """OCR сверка ок → «Оплатить» → чеки. Модалка UI не показываем."""
    _ = data
    _tap_pay(region, verbose=verbose)
    _wait_home_after_pay(region, verbose=verbose)


def alif_types_usd(pay_currency: str | None = None) -> bool:
    """True: в поле суммы I give USD, не сомони."""
    if pay_currency is None:
        from core.deals_ui_local import alif_pay_currency

        pay_currency = alif_pay_currency()
    return str(pay_currency or "").strip().lower() == "usd"


def alif_amount_text(
    data: TransferFormData,
    *,
    pay_currency: str | None = None,
) -> str:
    """Число для поля «Сумма». Доллары: 114,02. Сомони: 1053,55."""
    if alif_types_usd(pay_currency):
        usd = float(data.amount_usd or 0)
        if usd <= 0:
            raise BankFormError("Alif USD: нет I give USD для ввода")
        return format_tjs_input(usd, decimal=",")
    return format_tjs_input(data.amount_tjs, decimal=",")


def run_alif_transfer(
    data: TransferFormData,
    *,
    region: tuple[int, int, int, int],
    verbose: bool = True,
) -> None:
    """Главная → карта → счёт Visa → сумма → имя → подтверждение.

    После сверки карты и USD скрипт ждёт кнопку «Оплатить» и жмёт её.
    """
    first, last = split_alif_name(data.holder_name)
    if not first or not last:
        raise BankFormError("Alif: пустое имя получателя")

    amount_text = alif_amount_text(data)
    pay_usd = alif_types_usd()
    unit = "USD" if pay_usd else "с."
    info(
        f"Alif: *{data.account[-4:]} | {amount_text} {unit} | {first} / {last}"
    )

    _open_card_transfer(region, verbose=verbose)

    _tap(
        ["Номер карты получателя", "xxxx"],
        region,
        dy=_FIELD_DY,
        verbose=verbose,
    )
    _type(re.sub(r"\D", "", data.account), method="digits", label="карта", verbose=verbose)
    info("Alif: карта введена, ждём экран счёта")
    _wait_screen(
        ["Оплата со сч", "Моби", "Бонус", "Visa"],
        region,
        verbose=verbose,
    )
    account_hits = scan_screen(region)
    visa = find_visa_pay_account(account_hits)
    if visa is None:
        raise BankFormError(
            f"Alif: нет счёта Visa после «Моби» и «Бонус». "
            f"На экране: {_ocr_preview(account_hits)}"
        )
    tap_after_ocr(visa.x, visa.y, verbose=verbose, label=visa.text)
    time.sleep(0.2)

    hits = scan_screen(region)
    amount_hit = _find_amount_label(hits)
    if amount_hit is None:
        amount_hit = _wait_screen(["Сумма"], region, verbose=verbose)
    tap_after_ocr(
        amount_hit.x,
        amount_hit.y + _FIELD_DY,
        verbose=verbose,
        label="Сумма",
    )
    time.sleep(0.2)
    info(f"Alif: ввожу сумму {amount_text} {unit}")
    _type(amount_text, method="digits", label="сумма", verbose=verbose)
    ime_done(settle_sec=0.25, verbose=verbose)

    _tap(["Продолжить"], region, verbose=verbose)
    _wait_screen(["Данные получателя", "Имя"], region, verbose=verbose)
    seen_first, seen_last = existing_recipient_names(scan_screen(region))
    keep_first, keep_last = _alif_keep_name_fields(
        seen_first, seen_last, first, last
    )
    info(
        "Alif: ФИО на экране: "
        f"{seen_first or 'пусто'} / {seen_last or 'пусто'}"
    )
    if keep_first and keep_last:
        info("Alif: имя и фамилия уже стоят, не переписываю")
    else:
        if keep_first:
            info(f"Alif: имя уже стоит ({seen_first}), не трогаю")
        else:
            if seen_first:
                info(f"Alif: в имени «{seen_first}» — не то, пишу {first}")
            _tap(["Имя"], region, dy=_FIELD_DY, verbose=verbose)
            _type(first, method="hardware", label="имя", verbose=verbose)
            ime_done(settle_sec=0.25, verbose=verbose)
        if keep_last:
            info(f"Alif: фамилия уже стоит ({seen_last}), не трогаю")
        else:
            if seen_last:
                info(f"Alif: в фамилии «{seen_last}» — не то, пишу {last}")
            _tap(["Фамилия"], region, dy=_FIELD_DY, verbose=verbose)
            _type(last, method="hardware", label="фамилия", verbose=verbose)
            ime_done(settle_sec=0.35, verbose=verbose)

    _tap(["Продолжить"], region, verbose=verbose)
    _wait_screen(["Подтвердите перевод"], region, verbose=verbose)
    deadline = time.monotonic() + 8
    last_error: BankFormError | None = None
    while time.monotonic() < deadline:
        time.sleep(0.4)
        try:
            _verify_confirm(scan_screen(region), data)
            break
        except BankFormError as exc:
            text = str(exc)
            if "карты" in text or "нет USD" in text:
                raise
            last_error = exc
    else:
        assert last_error is not None
        raise last_error
    info("Alif: подтверждение сошлось")
    _finish_after_pay(region, data=data, verbose=verbose)
