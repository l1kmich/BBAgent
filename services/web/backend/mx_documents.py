from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:"
FORMATS = {
    "pain.001.001.09": ("CstmrCdtTrfInitn", "./PmtInf/CdtTrfTxInf", "./Amt/InstdAmt"),
    "pacs.008.001.08": ("FIToFICstmrCdtTrf", "./CdtTrfTxInf", "./IntrBkSttlmAmt"),
    "pacs.002.001.10": ("FIToFIPmtStsRpt", "./TxInfAndSts", "./OrgnlTxRef/IntrBkSttlmAmt"),
    "pacs.004.001.09": ("PmtRtr", "./TxInf", "./RtrdIntrBkSttlmAmt"),
}
SWIFT = "urn:swift:saa:xsd:saa.2.0"
BUSINESS_HEADER = NAMESPACE + "head.001."
SCHEMA_LOCATIONS = (
    Path(__file__).resolve().parent.parent / "mx_schemas",
    Path(__file__).resolve().parent.parent.parent / "bank" / "app" / "mx_schemas",
)


class InvalidMxDocument(ValueError):
    pass


@lru_cache(maxsize=len(FORMATS))
def _schema(version: str) -> etree.XMLSchema:
    for location in SCHEMA_LOCATIONS:
        path = location / f"{version}.xsd"
        if path.is_file():
            return etree.XMLSchema(etree.parse(str(path), etree.XMLParser(no_network=True)))
    raise InvalidMxDocument("Проверка формата MX временно недоступна.")


def _reasons(node: etree._Element, ns: dict) -> list[str]:
    return [
        reason
        for info in node.findall("./StsRsnInf", ns) + node.findall("./RtrRsnInf", ns)
        if (reason := " · ".join(info.xpath("./m:Rsn/*/text() | ./m:AddtlInf/text()", namespaces={"m": ns[None]})))
    ]


def _document(root: etree._Element) -> tuple[etree._Element, str | None]:
    if root.tag != f"{{{SWIFT}}}DataPDU":
        return root, None
    bodies = root.findall(f"{{{SWIFT}}}Body")
    if len(bodies) != 1:
        raise InvalidMxDocument("В конверте SWIFT должен быть один раздел Body.")
    children = [node for node in bodies[0] if isinstance(node.tag, str)]
    documents = [node for node in children if etree.QName(node).localname == "Document"]
    headers = [
        node for node in children
        if etree.QName(node).localname == "AppHdr" and (etree.QName(node).namespace or "").startswith(BUSINESS_HEADER)
    ]
    if len(documents) != 1 or len(headers) > 1 or len(children) != len(documents) + len(headers):
        raise InvalidMxDocument("В конверте SWIFT должен быть один документ MX.")
    if not headers:
        return documents[0], None
    header = headers[0]
    definitions = header.findall(f"{{{etree.QName(header).namespace}}}MsgDefIdr")
    if len(definitions) != 1 or not (definitions[0].text or "").strip():
        raise InvalidMxDocument("В заголовке SWIFT должен быть указан один тип сообщения.")
    return documents[0], definitions[0].text.strip()


def _first(node: etree._Element, ns: dict, *paths: str):
    for path in paths:
        value = node.find(path, ns)
        if value is not None:
            return value
    return None


def recognize_mx(payload: bytes) -> dict:
    if len(payload) > 65_536:
        raise InvalidMxDocument("MX-файл превышает лимит 64 КБ.")
    try:
        root = etree.fromstring(payload, etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        raise InvalidMxDocument("Не удалось прочитать XML документа MX.") from exc
    if root.getroottree().docinfo.doctype:
        raise InvalidMxDocument("Документ MX должен быть без объявления DTD.")
    document, declared_format = _document(root)
    qualified = etree.QName(document)
    uri = qualified.namespace or ""
    version = uri.removeprefix(NAMESPACE)
    if qualified.localname != "Document" or uri != NAMESPACE + version or version not in FORMATS:
        raise InvalidMxDocument("Этот формат MX не поддерживается.")
    if declared_format is not None and declared_format != version:
        raise InvalidMxDocument("Тип сообщения в заголовке SWIFT не совпадает с форматом документа.")
    if not _schema(version).validate(document):
        raise InvalidMxDocument(f"Документ не соответствует схеме {version}.")

    ns = {None: uri}
    body_name, tx_path, amount_path = FORMATS[version]
    body = document.find(body_name, ns)
    header = body.find("./GrpHdr", ns)
    transactions = []
    totals: dict[str, Decimal] = defaultdict(Decimal)
    warnings = []
    for tx in body.findall(tx_path, ns):
        amount = tx.find(amount_path, ns)
        if amount is None and version == "pain.001.001.09":
            amount = tx.find("./Amt/EqvtAmt/Amt", ns)
        if amount is None and version == "pacs.002.001.10":
            amount = _first(tx, ns, "./OrgnlTxRef/Amt/InstdAmt", "./OrgnlTxRef/Amt/EqvtAmt/Amt")
        currency = amount.get("Ccy") if amount is not None else None
        value = Decimal(amount.text.strip()) if amount is not None else None
        if value is not None:
            totals[currency] += value
        details = tx.find("./OrgnlTxRef", ns)
        if details is None:
            details = tx
        account = _first(details, ns, "./CdtrAcct/Id/IBAN", "./CdtrAcct/Id/Othr/Id")
        recipient = _first(details, ns, "./Cdtr/Nm", "./Cdtr/Pty/Nm")
        fields = {
            "id": tx.findtext("./PmtId/EndToEndId", namespaces=ns)
            or tx.findtext("./OrgnlEndToEndId", namespaces=ns)
            or tx.findtext("./OrgnlTxId", namespaces=ns)
            or tx.findtext("./RtrId", namespaces=ns)
            or tx.findtext("./StsId", namespaces=ns),
            "reference_id": tx.findtext("./OrgnlGrpInf/OrgnlMsgId", namespaces=ns),
            "recipient": recipient.text if recipient is not None else None,
            "account": account.text if account is not None else None,
            "amount": format(value, "f") if value is not None else None,
            "currency": currency,
            "purpose": " · ".join(details.xpath(
                "./m:RmtInf/m:Ustrd/text() | ./m:RmtInf/m:Strd/m:CdtrRefInf/m:Ref/text() | "
                "./m:RmtInf/m:Strd/m:AddtlRmtInf/text()", namespaces={"m": uri},
            )),
            "status": tx.findtext("./TxSts", namespaces=ns),
            "reasons": _reasons(tx, ns),
        }
        transactions.append({key: value for key, value in fields.items() if value})

    declared_count = header.findtext("./NbOfTxs", namespaces=ns)
    group_return = header.findtext("./GrpRtr", namespaces=ns) in {"true", "1"}
    if declared_count is not None and (transactions or not group_return) and int(declared_count) != len(transactions):
        warnings.append(f"В заголовке указано операций: {declared_count}. В файле найдено: {len(transactions)}.")
    control_sum = header.findtext("./CtrlSum", namespaces=ns)
    if control_sum is not None and len(totals) == 1 and sum(totals.values()) != Decimal(control_sum):
        warnings.append("Контрольная сумма в заголовке расходится с суммой операций.")
    header_return_amount = header.find("./TtlRtrdIntrBkSttlmAmt", ns)
    if not transactions and header_return_amount is not None:
        totals[header_return_amount.get("Ccy")] = Decimal(header_return_amount.text)

    groups = [
        {
            "id": group.findtext("./OrgnlMsgId", namespaces=ns),
            "reference_format": group.findtext("./OrgnlMsgNmId", namespaces=ns),
            "status": group.findtext("./GrpSts", namespaces=ns),
            "reasons": _reasons(group, ns),
            "status_counts": [
                {
                    "status": count.findtext("./DtldSts", namespaces=ns),
                    "count": int(count.findtext("./DtldNbOfTxs", namespaces=ns)),
                }
                for count in group.findall("./NbOfTxsPerSts", ns)
            ],
        }
        for group in body.findall("./OrgnlGrpInfAndSts", ns) + body.findall("./OrgnlGrpInf", ns)
    ]
    return {
        "method": "mx",
        "text": etree.tostring(root, encoding="unicode"),
        "fields": {},
        "mx": {
            "format": version,
            "id": header.findtext("./MsgId", namespaces=ns),
            "created_at": header.findtext("./CreDtTm", namespaces=ns),
            "groups": groups,
            "transactions": transactions,
            "amount_count": sum("amount" in tx for tx in transactions),
            "totals": [{"currency": currency, "amount": format(value, "f")} for currency, value in sorted(totals.items())],
            "warnings": warnings,
        },
    }
