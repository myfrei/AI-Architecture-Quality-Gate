# Матрица прослеживаемости требований OTUS

[Критерии приёмки](#критерии-приёмки) · [Архитектура](#архитектура) · [Стек](#стек) · [MVP](#mvp) · [Сдача](#сдача) · [Границы проверки](#границы-проверки)

Задание OTUS «Построение защищенной платформы мультимодального анализа корпоративных знаний с использованием графовых подходов». Тема MVP — **Advanced RAG**.

Сравните [P01 от архитектора](demo/full.png), [контроль с заменой топика](results/README.md#извлечение-и-цикл-cdc) и [тот же P01 от разработчика](demo/team.png). Во всех трёх случаях результат `BLOCK`. В первом виден обратный путь, во втором его нет, в третьем у пользователя нет права видеть эти связи. Разбор покрывает G04, K01 и K03.

**Проверено** означает, что в последнем столбце есть результат конкретного испытания или проверяемый материал сдачи. **Описано** означает, что подготовлена требуемая схема или обоснование. **Частично** указывает границу проверки.

## Критерии приёмки

G01–G04 охватывают автономность, развёртывание, поток данных и работу графа.

| ID | Требование | Решение | Проверка и результат |
| --- | --- | --- | --- |
| G01 | Автономная работа без облачных API | [ADR 0007](architecture/decisions/adr-0007-offline-deployment.md) и [запуск](../infra/stack.py). Образы и веса готовят заранее. | **Проверено.** [NET-01](results/README.md#разграничение-доступа-и-восстановление) — при запрете внешнего трафика ВМ и контейнеров прошли перезапуск, импорт в пустые индексы и проверки. [На T4](results/serving/t4/README.md#стенд-и-ограничения) исходящие правила убрали до запуска vLLM. [Как повторить](../infra/observability/README.md#проверка-автономности). |
| G02 | Deployment | [Целевое размещение](architecture/views/Deployment.svg) — DMZ, Internal, балансировка, пул GPU от 16 ГБ на устройство, Vault. | **Описано.** Сравнить с [учебным стендом](architecture/views/MVP.svg). На нём один узел, CPU и локальные файлы секретов. |
| G03 | Data Flow | [Поток данных](architecture/views/DataFlow.svg) и [публикация](../backend/archguard/ingest/publish.py). | **Описано.** [Проследить](architecture/ADD.md#3-поток-данных) путь документа через подтверждение факта, индексы и выборку до ссылки в отчёте. |
| G04 | GraphRAG с обходом связей | [ADR 0003](architecture/decisions/adr-0003-graph-retrieval.md), [Neo4j](../backend/archguard/retrieval/graph.py) и [анализ изменения](../backend/archguard/retrieval/impact.py). | **Проверено.** В [контроле P01](../tests/quality/README.md#контрольные-варианты) смена только топика убирает обратный путь, запрет остаётся. При остановке Neo4j P01 и P07 дают [REVIEW](acceptance/outages.json). |

Критичные требования OTUS применяются при любом выборе темы MVP.

| ID | Требование | Решение | Проверка и результат |
| --- | --- | --- | --- |
| K01 | B не получает данные закрытого документа | [ADR 0005](architecture/decisions/adr-0005-visibility.md) и [0012](architecture/decisions/adr-0012-project-context.md). [Сервер](../backend/archguard/api/access.py) задаёт область видимости. В неё входят разрешённые фрагменты и связи графа. | **Проверено.** [A → B → A](demo/README.md#сценарий-a--b--a) и [SEC-01–04](results/README.md#разграничение-доступа-и-восстановление). У B на P01 виден общий запрет без пути, закрытая вырезка возвращает 404. На P09 у B только REVIEW. |
| K02 | Control Plane и Data Plane | [Контейнеры](architecture/views/C2.svg). API, публикатор и агент управляют заданиями. Хранилища и сервер Qwen работают отдельно. E5 и mMARCO загружены в рабочие процессы. | **Проверено.** [Тесты топологии](../tests/test_stack.py), [границы процессов](architecture/ADD.md#2-c4-и-границы-процессов) и [состав стенда](acceptance/inventory.json). Физическое размещение см. G02. |
| K03 | Агент с состоянием и ветвлением | [ADR 0004](architecture/decisions/adr-0004-bounded-agent.md) и [LangGraph](../backend/archguard/agent/flow.py). Из `verify` возможен один возврат в `retrieve` за связью `WRITES`. | **Проверено.** [Тест агента](../tests/agent/check_agent.py) и [протокол](acceptance/README.md#проверка-оснований). Для одного P01 в FULL два раунда поиска, в TEAM один. |

## Архитектура

Раздел 1/3 задания, 40% оценки. Deployment и Data Flow приведены в G02 и G03. В разделе 2/3 также требуется обосновать выбор стека в ADR.

| ID | Требование | Материал | Что сверить |
| --- | --- | --- | --- |
| A01 | C4 Level 1 · Context | [C1](architecture/views/C1.svg) и [границы](architecture/ADD.md#1-контекст-и-границы) | **Описано.** Роли, пользовательские каналы, Git, трекер. ERP и CRM представлены утверждёнными описаниями интерфейсов. В MVP импорт локальный. |
| A02 | C4 Level 2 · Container | [C2](architecture/views/C2.svg) и [стенд](architecture/views/MVP.svg) | **Описано.** Проследить вызов от интерфейса через Nginx и FastAPI до воркера, Qdrant, Neo4j и локальной модели. |
| A03 | C4 Level 3 · Component | [C3](architecture/views/C3.svg) и [узлы агента](architecture/ADD.md#c3-агент) | **Описано.** Память на одно задание, планировщик, интерфейс [инструментов](../backend/archguard/agent/tools.py) и проверка результата. |
| A04 | C4 Level 4 · Code | [C4](architecture/views/C4.svg) и [код агента](../backend/archguard/agent/) | **Описано.** [Сопоставить](architecture/ADD.md#c4-устройство-агента-в-коде) состояние, зависимости, реализацию инструментов и генератор с [тестами переходов](../tests/agent/test_flow.py). |
| A05 | Sequence сложного запроса | [Последовательность P01](architecture/views/Sequence.svg), [ADR 0010](architecture/decisions/adr-0010-job-consistency.md) | **Описано.** Проверка входа, очередь, [ранжирование](../backend/archguard/retrieval/rerank.py), цикл с вызовом инструментов, проверка ответа, выдача по ID. [Сценарий в Jaeger](demo/README.md#как-прочитать-трассу-и-метрики). |
| A06 | ER, история и RBAC | [ER](architecture/views/ER.svg) и [миграции](../infra/postgres/migrations/) | **Описано.** Связать `chunk` с `vector_point` в Qdrant. Проверить сессию, вход и выход ревью, аудит, членство, роли и [области доступа](architecture/ADD.md#контроль-видимости). |
| A07 | ADR и анализ альтернатив | [Реестр 12 решений](architecture/ADD.md#7-реестр-решений) и [порядок ревью](architecture/decisions/adr-0001-record-architecture-decisions.md) | **Описано.** Например, в [ADR 0006](architecture/decisions/adr-0006-local-generation.md) сопоставлены серверы и требования к памяти. ADR 0001 имеет статус `active`, остальные 11 ожидают разбора с владельцем (`draft`). |

## Стек

Раздел 2/3. Оркестрация проверяется в K03. Проверены [llama.cpp на CPU](../infra/agent/gguf.yaml) и [vLLM на Tesla T4](../infra/agent/vllm.yaml).

| ID | Требование | Решение | Проверка и результат |
| --- | --- | --- | --- |
| S01 | Высокопроизводительный сервер LLM | [ADR 0006](architecture/decisions/adr-0006-local-generation.md) и [профиль vLLM](../infra/agent/vllm.yaml). [Сравнение с CPU](results/serving/README.md#запрос-p01). | **Проверено.** vLLM 0.14.1 на Tesla T4. Пять раундов P01, 15 ответов. Медиана ожидания при двух прямых клиентах 1,84 с. [Агент и API](results/serving/t4/README.md#проверка-прав-и-решений) проверены отдельно. |
| S02 | Квантование для потребительской GPU | [Закреплённые веса](../infra/generation.py). Qwen2.5-7B-Instruct AWQ 4 бита для GPU, Qwen2.5-1.5B-Instruct GGUF Q4_K_M для CPU. | **Частично.** [Проверены оба формата](results/serving/README.md). Пик по отсчётам T4 с Marlin при прогреве и запросах составил 12 835 из 15 360 МиБ. T4 относится к серверным картам. На потребительской GPU прогон не проводили. |
| S03 | Оптимизация KV-кэша | [Параметры](../infra/agent/vllm.yaml), [журнал](results/serving/t4/vllm-start.jsonl), [два длинных запроса](results/serving/README.md#два-длинных-запроса). | **Проверено.** При доле памяти 0,85 в KV-кэше 114 176 позиций. Две активные последовательности, каждая по 3 712 + 384 токена, завершились за 13,45 с. Общий кэш префиксов выключен. |
| S04 | Открытая модель с поддержкой русского языка | [Qwen2.5-Instruct](../infra/agent/README.md#локальные-профили), готовые веса. [Модель](../infra/agent/README.md#что-получает-qwen) выбирает порядок кодов и оснований. | **Проверено.** [505 ответов в режиме MODEL](acceptance/isolated/README.md) на CPU. Русский текст фактов формирует приложение. Качество свободного диалога не оценивали. |
| S05 | Локальная векторная БД | [Qdrant](../infra/qdrant/bootstrap.py), [поиск](../backend/archguard/retrieval/store.py) с фильтрацией по проекту, области и версии до выдачи. | **Проверено.** [Тесты индекса](../tests/ingest/test_indexes.py) и [измерения Quiz](results/README.md#условия-измерения). Векторы размерности 384, в FULL 10 фрагментов, в TEAM 5. |
| S06 | OpenTelemetry и трассы запросов | [ADR 0008](architecture/decisions/adr-0008-observability.md), [инструментирование](../backend/archguard/telemetry.py), [Collector](../infra/observability/collector.yaml) и Jaeger. | **Проверено.** [Тест трасс](../tests/observability/check_observability.py). На новой установке в [505 трассах](acceptance/isolated/README.md#где-проходит-время) генерация уложилась во время выполнения задания. [Разбор семи расхождений в первой серии](acceptance/timing/README.md). |
| S07 | Prometheus и Grafana, задержка и токены/с | [Prometheus](../infra/observability/prometheus.yaml), [панель Grafana](../infra/observability/grafana/dashboards/archguard.json), [определения метрик](../infra/observability/README.md#как-читать-метрики). | **Проверено.** [19 запросов Grafana](results/serving/t4/checks.jsonl), [показания GPU](results/serving/t4/gpu-load.jsonl) и [задержка API](results/serving/t4/README.md). Скорость декодирования по счётчикам vLLM вынесена в [прямой замер](results/serving/README.md#запрос-p01). |

## MVP

Раздел 3/3 требует реализации одной темы. Для Advanced RAG проверяем извлечение знаний, вклад графа и обоснованность вердикта.

| ID | Требование | Реализация | Проверка и результат |
| --- | --- | --- | --- |
| M01 | Сквозной импорт скана, таблицы PDF и схемы | [ADR 0009](architecture/decisions/adr-0009-evidence-extraction.md), [извлечение](../backend/archguard/ingest/extract.py) и [разбор стрелок](../backend/archguard/ingest/diagram.py). Куратор сверяет вырезки до публикации. | **Проверено.** На [пяти файлах Quiz](../examples/quiz/sources/) декодер нашёл [10 из 10 фактов](results/README.md#извлечение-и-цикл-cdc) до подтверждения. Поддержаны [определённые макеты](../infra/ingest/README.md#границы-распознавания) таблиц и схем WRITES. Произвольные чертежи не испытывались. |
| M02 | GraphRAG и сохранение контекста | [Путь P01](architecture/ADD.md#мультимодальный-graphrag) соединяет два ребра патча с подпиской из PDF и записью из схемы. [Протокол сравнения](../tests/evaluation/) допускает расширение контекста. | **Проверено.** В [эксперименте Quiz](results/README.md#что-дал-граф) на 12 патчах векторный поиск нашёл 10 из 19 обязательных оснований, с графом — 19 из 19. Модель верно процитировала 18 из 19, самостоятельно заблокировала 0 из 6 нарушений. |
| M03 | Контроль вывода и ссылок | По [ADR 0002](architecture/decisions/adr-0002-gate-authority.md) вердикт вычисляют правила. [Валидатор](../backend/archguard/agent/explanation.py) сверяет коды и ссылки, при ошибке берёт шаблон. | **Проверено.** [Повтор API](acceptance/README.md#проверка-оснований) — 12 совпадений с разметкой, три REVIEW при нехватке данных. [Тесты пояснений](../tests/agent/test_explanation.py) проверяют отклонение неверного черновика. |

**Другие темы на выбор.** В части Cognitive Architecture реализован ограниченный цикл K03. В части Security есть [фильтр входа](../backend/archguard/ingest/guard.py) и контроль выхода M03. В [SEC-05](results/README.md#разграничение-доступа-и-восстановление) PDF с тестовым контактом отклонён с HTTP 422. Словарь признаков персональных данных и недоверенных инструкций ограничен.

## Сдача

| ID | Требование | Материал | Проверка и результат |
| --- | --- | --- | --- |
| D01 | Монорепозиторий, `infra/` | [Compose](../infra/compose.yaml), [профили](../infra/stack.py), [ADR 0011](architecture/decisions/adr-0011-project-packages.md) | **Проверено.** [Ядро из архива](acceptance/isolated/README.md#стенд) приняло три проекта без перезапуска 15 сервисов. [Запуск с чистого каталога](demo/README.md#стенд-с-чистого-каталога). |
| D02 | `backend/`, агент и API на Python | [Агент](../backend/archguard/agent/flow.py), [FastAPI](../backend/archguard/api/http.py), [OpenAPI](openapi.yaml) | **Проверено.** [Сценарий API](../tests/api/check_api.py) и [результаты Quiz](acceptance/gate.json). Проверить три исхода на P03, P01 и U01. |
| D03 | `docs/`, архитектурное описание | [ADD в Markdown](architecture/ADD.md), [исходники и SVG](architecture/views/) | **Описано.** Четыре уровня C4, пять дополнительных схем и реестр ADR. [Проверка комплекта](../tests/demo/verify.py) работает без Git. |
| D04 | Видео 5–7 минут | [Запись](demo/ArchGuard-Projects.mp4), [главы](demo/README.md#главы) и [субтитры](demo/ArchGuard.ru.srt) | **Проверено.** 6 мин 55 с без звука. Интерфейс, граф, трассы P01, испытания CPU и T4, сравнение пояснений и условия пилота. |
| D05 | Трассы в видео | [Jaeger и Grafana](demo/README.md#как-прочитать-трассу-и-метрики) | **Проверено.** С [04:53](demo/ArchGuard.ru.srt) видны два прохода в FULL, один в TEAM и локальная генерация. |
| D06 | Журналы vLLM в видео | [Видео](demo/ArchGuard-Projects.mp4), [строки журнала](results/serving/t4/vllm-start.jsonl) и [замер](results/serving/vllm.json) | **Проверено.** С 05:59 показаны строки запуска vLLM 0.14.1 на T4, с 06:09 — работа с двумя запросами. Время в журнале указано в UTC. |
| D07 | Визуализация графа в браузере БД | [Просмотр подграфа](demo/README.md#проверка-графа) | **Проверено.** В 03:51 показан [снимок Neo4j Browser](demo/neo4j-browser.png) с запросом и шестью связями, в 04:07 — локальная выгрузка. |
| D08 | Нагрузочный отчёт на своём оборудовании | [Методика](../tests/load/projects.py), [данные](acceptance/isolated/mixed/c2.json), [сводка](acceptance/isolated/summary.json) | **Проверено.** [ARM64, 5 vCPU, 6 ГиБ](acceptance/isolated/README.md), два клиента, 136 проверок за 300 с, 0,453 RPS. p95 Quiz 5,454 с, Orders 5,365 с. [Отдельный прогон Quiz на T4](results/serving/t4/README.md). Предел пропускной способности не измеряли. |
| D09 | Сдать минимум за 8 дней до защиты | История отправок в личном кабинете OTUS | **Вне репозитория.** Дату подачи фиксирует система OTUS. |

### Желательно

| ID | Требование | Текущее поведение | Статус |
| --- | --- | --- | --- |
| O01 | Потоковый ответ пользователю | [SSE](../backend/archguard/api/http.py), [обработка событий](../frontend/src/events.ts) и [проверки](../tests/api/test_progress.py). | **Частично.** Пользователь видит [ход LangGraph до DONE](acceptance/README.md#повторная-проверка-27-декабря). Отчёт приходит через отдельный GET после guard и проверки прав. Токены модели не транслируются. |
| O02 | Тесты промптов с LLM-as-a-Judge | [Слепое сравнение и извлечение полей](explanations/context/README.md#проверка-модели-судьи), [тесты оценивания](../tests/judge/test_score.py). | **Проверено.** Qwen3 дала 90 ответов. Судья провалил контроль с подменами, поэтому его оценки не влияют на вердикт. |

## Границы проверки

На CPU проверены несколько проектов и роли. На T4 повторили [испытание Quiz](results/serving/t4/README.md) и [замер модели](results/serving/README.md). Сервисы запускались после закрытия исходящего доступа в интернет. Для администрирования оставался SSH с одного адреса. Независимый владелец проекта [в приёмке](acceptance/owner.md) не участвовал.

[Сравнение шаблонов и Qwen](explanations/context/README.md) проверяет текст объяснения и задержку. В [расчёте TCO](economics/README.md#сколько-стоит-ожидание-qwen) время работы ревьюера задано как допущение.

## Проверка без стенда

В корне репозитория или полной поставки `ArchGuard-OTUS` достаточно Python 3.11+.

```bash
python3 -B -S -m tests.demo.verify
python3 -B -S -m tests.load.projects score docs/acceptance/isolated
```

Первая команда проверяет наличие и уникальность ID, ссылки и комплект документов. Она запускает CLI для P03 (`PASS`), P01 (`BLOCK`), U01 (`REVIEW`) и сверяет сохранённые отчёты. Оценка статусов остаётся за проверяющим. Вторая команда пересчитывает нагрузку из исходных наблюдений. Замеры D08 относятся к `5529a36`. Для нового прогона нужны [выделенный стенд](acceptance/README.md#как-повторить-на-выделенном-стенде) и зафиксированная версия кода.
