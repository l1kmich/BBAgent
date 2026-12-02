"""Deterministic local fixture adapter, independent of the integration transport."""
import json
import re
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

TRANSACTIONS = [
    {"id": "DOC-1042", "date": "2026-11-25", "recipient": "ООО «Ромашка»",
         "amount": "1500.00", "currency": "BYN", "purpose": "Оплата поставки по счёту №42"},
    {"id": "DOC-1050", "date": "2026-11-28", "recipient": "ООО «Агро-Плюс»",
         "amount": "300.00", "currency": "BYN", "purpose": "Оплата поставки"},
]
TRANSACTIONS += json.loads(Path(__file__).with_name('organizer_transactions.json').read_text(encoding='utf-8'))
CANDIDATES = ["ООО «Агро-Плюс»", "ООО «Агро Сервис»"]


def run_demo(message, balance, previous):
    query = message.lower().strip()
    if query.startswith("почему") and previous:
        return {key: previous[key] for key in ("trace", "sources", "forecast") if key in previous} | {
            "status": "answered", "answer": "По предыдущему запросу: " + previous["answer"]
        }

    def result(answer, *steps, status="answered", **data):
        return dict(status=status, answer=answer, trace=[
            {"operation": operation, "outcome": outcome} for operation, outcome in steps
        ], **data)

    if previous and previous.get("pending_message") and not any(
        word in query for word in ("баланс", "прогноз", "найди", "отмени", "повтори", "заплати", "переведи")
    ):
        query = previous["pending_message"].lower() + " " + query
    if "ошибк" in query or query == "500":
        return result("Банк не смог вернуть данные (HTTP 500). Повторите запрос позже или проверьте операцию по выписке.",
                      ("GET /documents", "HTTP 500: поиск не завершён"), status="failed")
    if "хватит" in query or "прогноз" in query:
        expense = Decimal("700.00")
        return result("Прогноз по расчётному счёту в BYN. Укажите дату и сумму покупки, если нужно проверить конкретный платёж.",
                      ("GET /balance", f"{balance:.2f} BYN"),
                      ("GET /documents", "Ожидаемая аренда: 700 BYN"),
                      ("Расчёт", f"{balance:.2f} − 700.00 = {balance-expense:.2f} BYN"),
                      forecast={"currency": "BYN", "balance": f"{balance:.2f}", "incoming": "0.00",
                                    "outgoing": "700.00", "expected": f"{balance-expense:.2f}",
                                    "horizon": "До 4 декабря 2026",
                                    "assumptions": ["Ожидаемая аренда составит 700 BYN."],
                                    "gaps": ["Подтверждённых данных о будущих поступлениях нет."]})
    if "баланс" in query or "сколько" in query or "остаток" in query:
        return result(f"Доступно {balance:.2f} BYN на расчётном счёте.",
                      ("GET /balance", f"{balance:.2f} BYN"),
                      bank_result={"operation": "Balance", "available": f"{balance:.2f}", "currency": "BYN"})
    repeat = "повтор" in query
    payment = repeat or any(word in query for word in ("оплати", "перевед", "заплати", "подготовь платёж"))
    search = payment or any(word in query for word in ("найди", "операци", "выписк", "транзакц"))
    if not search:
        return result("Уточните, что сделать: проверить баланс, найти операцию, подготовить платёж или рассчитать прогноз.",
                      ("Разбор запроса", "Не определено банковское действие"), status="clarify")
    if "агро" in query and not any(name.lower() in query for name in CANDIDATES):
        return result("Нашёл двух получателей. Кого выбрать?", ("GET /counterparties", "Два совпадения"),
                      status="clarify", choices=[{"label": name, "message": f"{message} — {name}"} for name in CANDIDATES])
    recipient = next((name for name in CANDIDATES if name.lower() in query), None)
    recipient = recipient or next((
        item["recipient"] for item in TRANSACTIONS[2:]
        if item["recipient"].lower().split()[-1] in query
    ), None)
    if "ромаш" in query:
        recipient = TRANSACTIONS[0]["recipient"]
    if repeat and recipient is None and previous and previous.get("sources") and "этому" in query:
        recipient = previous["sources"][0]["recipient"]
    sources = [item for item in TRANSACTIONS if item["recipient"] == recipient]
    if not payment or repeat:
        if not sources:
            return result("За выбранный период операций не найдено. Уточните контрагента или измените период.",
                          ("GET /documents", "0 совпадений"), status="clarify")
        source = sources[-1]
        if not payment:
            return result(f'Найдено: {source["recipient"]}, {source["amount"]} BYN, {source["date"]}.',
                          ("GET /documents", source["id"]), sources=[source])
        amount, purpose = Decimal(source["amount"]), source["purpose"]
    else:
        amounts = re.findall(r"(?<!\w)-?\d+(?:[ \u00a0]\d{3})*(?:[.,]\d{1,2})?", query)
        amount = Decimal(amounts[0].replace(" ", "").replace("\u00a0", "").replace(",", ".")) if amounts else None
        if amount is not None and amount <= 0:
            return result("Сумма должна быть больше нуля. Укажите положительную сумму.",
                          ("Проверка суммы", "Значение вне допустимого диапазона"), status="clarify")
        if not recipient or amount is None:
            return result("Укажите сумму и получателя, чтобы подготовить платёж.",
                          ("Проверка параметров", "Не хватает обязательных полей"), status="clarify", pending_message=query)
        purpose = "Оплата поставки"
    reserve_match = re.search(r"минимум\s+(\d+)", query)
    reserve = Decimal(reserve_match[1]) if reserve_match else Decimal(0)
    if amount + reserve > balance:
        return result(f"Платёж заблокирован. Не хватает {amount + reserve - balance:.2f} BYN. Уменьшите сумму или пополните счёт.",
                      ("GET /balance", f"{balance:.2f} BYN"),
                      ("Проверка средств", f"Нужно {amount + reserve:.2f} BYN"), status="failed", sources=sources)
    steps = [("GET /documents", sources[-1]["id"])] if repeat else [("GET /counterparties", recipient)]
    return result("Черновик готов. Проверьте реквизиты и подтвердите отправку.",
                  *steps, ("GET /balance", f"{balance:.2f} BYN"),
                  ("POST /documents", "Черновик сохранён"), status="waiting_confirmation",
                  sources=[source] if repeat else [],
                  payment={"id": str(uuid4()), "version": 1, "recipient": recipient, "account": next((item["account"] for item in sources if "account" in item), "DEMO •••• 1042"),
                               "purpose": purpose, "amount": f"{amount:.2f}", "fee": "0.00", "total": f"{amount:.2f}",
                               "currency": "BYN", "reserve": f"{reserve:.2f}"})

