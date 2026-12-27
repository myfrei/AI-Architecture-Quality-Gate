workspace "ArchGuard" "Архитектурный контроль нескольких проектов" {
    !identifiers hierarchical
    !impliedRelationships false
    model {
        operator = person "Оператор" "Регистрирует пакеты и назначает роли в проектах."
        dev = person "Разработчик" "Проверяет патч в TEAM."
        owner = person "Куратор" "Утверждает знания и проверяет патчи в FULL."
        git = softwareSystem "Git и CI" "Хранят версии и статус проверки."
        kb = softwareSystem "База знаний" "Хранит ADR, таблицы и схемы."
        erp = softwareSystem "ERP и CRM" "Хранят описания интерфейсов."
        tracker = softwareSystem "Трекер задач" "Хранит цель изменения и условия приёмки."
        iam = softwareSystem "Корпоративный IdP" "Подтверждает личность и группы."
        ag = softwareSystem "ArchGuard" "Проверяет патч и показывает основания решения." {
            registry = container "Управление проектами" "Проверяет пакет и записывает версию и назначения ролей." "CLI · Python" "Control"
            ui = container "Интерфейс ревью" "Показывает патч, путь и источники." "Браузер" "Edge"
            edge = container "Шлюз" "Отдаёт UI и ограничивает размер запроса." "Nginx" "Edge"
            api = container "Review API" "Проверяет членство и права, ведёт очередь и импорт." "FastAPI" "Control"
            decoder = container "Декодер" "Извлекает факты и области без сетевого доступа." "OCR, Python" "Data"
            ingest = container "Публикация" "Строит проекции TEAM и FULL. Активирует снимок." "Python, E5" "Control"
            agent = container "Агент ревью" "Проверяет патч по разрешённым фактам." "Python, LangGraph" "Control" {
                claim = component "Исполнитель" "Сверяет проект, версию, аренду и права." "api.worker"
                plan = component "Оркестратор" "Выбирает ветку и следит за временем." "Agent · StateGraph"
                memory = component "Память вызова" "Хранит факты и счётчики только для одного задания." "_Memory"
                diff = component "Разбор патча" "Сверяет SHA и вычисляет изменения захвата." "Tools.parse"
                search = component "Поиск" "Ограничивает кандидатов до top-k и ранжирует их." "E5 · mMARCO"
                tools = component "План и инструменты" "Выбирает CDC, OWNERSHIP или SOCKETS. Сверяет связи." "Tools.plan · call · verify"
                check = component "Правила" "Применяют правила проекта к изменению." "Tools.decide · analyze"
                output = component "Пояснение" "Сверяет коды и ссылки. При ошибке берёт шаблон." "prepare · render"
            }
            pg = container "Реестр и очередь" "Пакеты, права, редакции, факты, отчёты и аудит." "PostgreSQL" "Store"
            files = container "Исходники и вырезки" "Хранит байты по SHA-256." "Том ingest_objects" "Store"
            q = container "Векторный индекс" "Отбирает фрагменты в выбранной проекции." "Qdrant" "Store"
            reader = container "Чтение графа" "Сверяет связи и пути. Разрешены только edges и paths." "Python, Unix socket" "Store"
            neo = container "Граф знаний" "Хранит утверждённые связи с источниками." "Neo4j" "Store"
            llm = container "Локальная Qwen" "Упорядочивает основания. Профиль GGUF." "llama.cpp" "Data"
            obs = container "Сбор трасс" "Отбирает технические поля и передаёт их в Jaeger." "OTel Collector" "Ops"
        }
        dev -> ag "Проверяет патч"
        owner -> ag "Утверждает факты"
        erp -> kb "Публикуют контракты"
        kb -> ag "Поставляет документы"
        tracker -> ag "Передаёт цель задачи"
        git -> ag "Передаёт патч и SHA"
        ag -> iam "Сверяет личность"
        operator -> ag.registry "Регистрирует проект"
        ag.registry -> ag.pg "Записывает версии и назначения" "SQL"
        dev -> ag.ui "Открывает проверку"
        owner -> ag.ui "Подтверждает факты"
        ag.ui -> ag.edge "Получает этапы и отчёт" "HTTP, SSE"
        ag.edge -> ag.api "Передаёт запрос в Unix-сокет" "HTTP, Unix socket"
        ag.api -> ag.decoder "Передаёт файл в Unix-сокет" "Unix socket"
        ag.api -> ag.pg "Ставит задания" "SQL"
        ag.api -> ag.files "Сохраняет файлы"
        ag.ingest -> ag.pg "Публикует снимок" "SQL"
        ag.ingest -> ag.files "Сверяет вырезки"
        ag.ingest -> ag.q "Записывает векторы"
        ag.ingest -> ag.neo "Публикует связи"
        ag.agent -> ag.pg "Берёт и завершает задания" "SQL"
        ag.agent -> ag.q "Ищет фрагменты"
        ag.agent -> ag.reader "Проверяет пути" "Unix socket"
        ag.reader -> ag.neo "Читает связи" "Cypher"
        ag.agent -> ag.llm "Запрашивает пояснение" "HTTP"
        ag.api -> ag.obs "Передаёт трассы" "OTLP"
        ag.agent -> ag.obs "Передаёт трассы" "OTLP"
        ag.agent.claim -> ag.agent.plan "Запускает проверку"
        ag.agent.claim -> ag.pg "Сохраняет отчёт"
        ag.agent.plan -> ag.agent.memory "Обновляет состояние"
        ag.agent.plan -> ag.agent.diff "Проверяет вход"
        ag.agent.plan -> ag.agent.search "Ищет факты"
        ag.agent.plan -> ag.agent.tools "Вызывает инструмент"
        ag.agent.tools -> ag.agent.search "Уточняет WRITES один раз"
        ag.agent.plan -> ag.agent.check "Принимает решение"
        ag.agent.check -> ag.agent.output "Передаёт основания"
        ag.agent.search -> ag.q "Отбирает фрагменты"
        ag.agent.tools -> ag.reader "Подтверждает связи" "Unix socket"
        ag.agent.output -> ag.llm "Запрашивает пояснение"
    }
    views {
        systemContext ag "C1" "Внешние интеграции предусмотрены для промышленной установки." {
            title "C1. Целевой контекст ArchGuard"
            include *
            include erp
            autoLayout tb
        }
        container ag "C2" "Профиль GGUF · синий — управление, зелёный — данные, фиолетовый — вход, охра — трассировка." {
            title "C2. Контейнеры ядра MVP"
            include dev owner operator ag.registry ag.ui ag.edge ag.api ag.decoder ag.ingest ag.agent ag.pg ag.files ag.q ag.reader ag.neo ag.llm ag.obs
            autoLayout tb
        }
        component ag.agent "C3" "Синим показаны компоненты review-worker, зелёным — зависимости процесса." {
            title "C3. Компоненты агента MVP"
            include *
            autoLayout tb
        }
        styles {
            element "Element" {
                background #485b72
                color #ffffff
                shape RoundedBox
            }
            element "Person" {
                background #21334b
                shape Person
            }
            element "Control" {
                background #1d519c
            }
            element "Component" {
                background #1d519c
            }
            element "Store" {
                shape Cylinder
                background #126853
            }
            element "Data" {
                background #126853
            }
            element "Ops" {
                background #834f1c
            }
            element "Edge" {
                background #564992
            }
            element "Software System" {
                background #485b72
            }
            relationship "Relationship" {
                color #52677d
            }
        }
    }
}
