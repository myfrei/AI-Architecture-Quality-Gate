"""Reviewed phrases and evidence roles. Project packages cannot supply prompt text."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RuleText:
    code: str
    document: str
    meaning: str
    change: str
    proof: str
    named_change: str


RULES = {
    "CDC-01": RuleText(
        "CAPTURE_OUTSIDE_ALLOWLIST",
        "adr-cdc",
        "Нарушение списка разрешённых таблиц",
        "Коннектор начинает захватывать новую таблицу.",
        "Эта таблица отсутствует в разрешённом списке.",
        "Коннектор начинает захватывать таблицу {target}.",
    ),
    "DB-01": RuleText(
        "CROSS_SERVICE_WRITE",
        "ownership",
        "Запись в таблицу другого сервиса",
        "Сервис меняет целевую таблицу запроса UPDATE.",
        "Согласно реестру, за новую таблицу отвечает другой сервис.",
        "Сервис начинает изменять таблицу {target}.",
    ),
    "WS-01": RuleText(
        "BYPASS_GATEWAY",
        "sockets",
        "Клиентское подключение в обход шлюза",
        "Сервис открывает новый клиентский маршрут WebSocket.",
        "По правилам клиентских подключений такой маршрут может открыть только шлюз.",
        "Сервис открывает клиентский маршрут WebSocket {target}.",
    ),
}
