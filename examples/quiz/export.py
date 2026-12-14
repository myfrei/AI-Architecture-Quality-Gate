"""Export the original demonstration as a standalone v1 project, without labels."""

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from examples.quiz.request import catalog  # noqa: E402


def export(output: Path) -> None:
    legacy = json.loads((HERE / "quiz.json").read_text())
    services = json.loads((HERE / "services.json").read_text())
    output.mkdir()
    files = []
    for path, body in legacy["base_files"].items():
        target = output / "base" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        if path.startswith("cdc/"):
            service = target.stem
            parser = "cdc.json.v1"
        else:
            service = services[path.split("/")[1]]
            parser = "sql.update.v1" if path.endswith(".sql") else "websocket.json.v1"
        files.append(dict(path=path, service=service, parser=parser))
    sources = []
    (output / "sources").mkdir()
    for key, kind, scope, title in (
        ("adr-cdc", "capture.png", "TEAM", "Политика CDC"),
        ("connector-table", "consumers.pdf", "FULL", "Подписчики топиков"),
        ("delivery-flow", "writes.png", "FULL", "Поток записи"),
        ("ownership", "ownership.pdf", "TEAM", "Владельцы таблиц"),
        ("sockets", "websocket.png", "FULL", "Клиентские подключения"),
    ):
        file = f"sources/{key}.{kind.split('.')[1]}"
        shutil.copyfile(HERE / file, output / file)
        sources.append(dict(key=key, file=file, title=title, extractor=kind + ".v1", scope=scope))
    config = dict(
        schema_version=1,
        project_id=legacy["project_id"],
        display_name="Quiz",
        files=files,
        sources=sources,
        rules=[
            dict(id="DB-01", type="ownership.write.v1", bindings={"ownership": "ownership"}),
            dict(id="WS-01", type="websocket.gateway.v1", bindings={"sockets": "sockets"}),
            dict(
                id="CDC-01",
                type="cdc.capture.v1",
                bindings={k: k for k in ("adr-cdc", "connector-table", "delivery-flow")},
                parameters=legacy["policy"],
            ),
        ],
    )
    config["catalog"] = {
        "P01": {"title": "Расширение захвата CDC", "compare": "P03"},
        "P02": {"title": "Маршрут status в аудит"},
        "P03": {"title": "Отдельный коннектор аудита"},
        "P04": {"title": "Смена топика status"},
        "P05": {"title": "Изменение доставки из Quiz"},
        "P06": {"title": "Изменение балла из Notification"},
        "P07": {"title": "Запись результата Quiz"},
        "P08": {"title": "Обновление доставки"},
        "P09": {"title": "Маршрут /status в worker"},
        "P10": {"title": "Маршрут /updates в worker"},
        "P11": {"title": "Второй маршрут шлюза"},
        "P12": {"title": "Смена маршрута шлюза"},
        "U01": {"title": "Подстановка в захвате"},
        "U02": {"title": "Обновление external.result"},
        "U03": {"title": "Наследование маршрутов"},
    }
    for name, value in (("project", config), ("requests", catalog())):
        (output / f"{name}.json").write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    export(cli.parse_args().directory)
