# Архитектура системы SBProduction (MES / ERP)

Техническое описание модулей, расчётного ядра, генераторов ЧПУ, складского учёта, цехового трекинга и встроенной
справки.

## 1. Технологический стек и общие стандарты

* **Backend:** Python 3.14 / Django 6.0.3, Django REST Framework.
* **БД:** SQLite (разработка) / PostgreSQL (продакшен, переключается через `DB_ENGINE`).
* **Валидация схем и спецификаций:** Pydantic v2 (`EngineeringRulesConfig`, `OrderSpec`, `ProductionSpec`).
* **Админ-панель:** `django-unfold` + `django-json-widget` (RTL-интерфейс, боковое меню разделено по ролям: ЧПУ,
  Инженерия, Каталог, Материалы, Пазлы, Заказы и Журналы).
* **Frontend (цех и менеджеры):** Bootstrap 5 RTL, Select2, Vanilla JS, шаблоны на иврите (`dir="rtl"`,
  `LANGUAGE_CODE = 'he'`, `TIME_ZONE = 'Asia/Jerusalem'`).
* **Единицы измерения и язык:**
    * Все линейные размеры, зазоры, толщины и высоты в БД, инженерных правилах и `OrderSpec` хранятся строго **в
      сантиметрах (см)**.
    * Конвертация в **миллиметры (мм)** выполняется только на границе генераторов ЧПУ (`EssepigiDriver`, `AccordDriver`)
      и этикеток (`DoorLabel`).
    * Весь пользовательский UX/UI, ошибки валидации, подсказки (`help_text`), всплывающие уведомления и документация
      `/help/` ведутся на **иврите**.

---

## 2. Структура приложений Django (`apps/`)

```text
SBProduction/
├── SBProduction/              # Настройки проекта, корневой urls.py, конфигурация Unfold
├── apps/
│   ├── accounts/              # Пользователи (accounts.User), роли (ADMIN и др.), авторизация
│   ├── catalog/               # Иерархия продукции, серии, фасады, материалы, фурнитура, кастомизаторы
│   ├── engineering/           # JSON-правила конструктива, BOM, стандарты высот, маршруты, ЧПУ-макросы, пазлы
│   ├── orders/                # Заказы, батчи, группы, позиции, шаблоны групп, складские накладные
│   └── production/            # Расчётное ядро (engine/), ЧПУ (cnc/), наклейки (labels/), отчёты, трекинг, /help/
├── docs/help/                 # Пользовательская и админская документация на иврите (01..06 *.md)
└── templates/                 # Глобальный base.html (RTL, Toast, Offcanvas ошибок, sbConfirm) и шаблоны модулей
```

### Ключевые ответственности модулей

1. **`apps.catalog` (Каталог и номенклатура):**
    * Иерархия: `ProductType` (*משפחת מוצרים*) → `ProductFamily` (*דגם*) → `ProductModel` (*תת-דגם*, пересечение
      `ProductFamily × Series`).
    * `SubstitutesMixin`: единый механизм JSON-подмен по `SKU` для `Material` и `Hardware` (ключи `"outward"`,
      `"double_door"`, теги кастомизаторов, приоритет `"<условие>:<код_модели>"` → `"<условие>"`).
    * `Customizer`: гибкие опции заказа с параметрами `par1..par5` (закрытые списки `KEY:תווית` или `SKU=...:תווית`),
      поддержкой `outward_replacement`, `bom_overrides` и привязкой к плагинам (`plugin_code`).

2. **`apps.engineering` (Инженерные правила и нормативы):**
    * `ProductEngineeringRule`: типизированный JSON конструктива на уровне `ProductFamily` с переопределениями по сериям
      в ключе `"models": {"LINEA": {...}}` (валидация через Pydantic `EngineeringRulesConfig`, включая `rebate`,
      `cnc_limits`, `cut_coefficients`).
    * `BOM`: спецификация материалов (с расходом), фурнитуры и базовых пресетов пазла. Поддерживает наследование через
      `ProductModel.parent_model`.
    * `LockStandardHeight` / `HingeStandardHeight`: таблицы расчёта высот замка (с учётом шага и допуска выравнивания в
      батче `alignment_tolerance`) и петель (`value1..value5`).
    * `ProductionStation` / `ProductionRoute` / `CustomizerProductionStation`: маршрутизация по станциям, альтернативные
      станки при выходе за габариты и фазы (`is_phase1`).
    * `HardwareMacroFile`, `CustomizerMacroFile`, `FrontEngravingFile`, `PerimeterRoutingFile`: маппинг ЧПУ-макросов и
      машинозависимых JSON-параметров (`MachineParamsMixin`).
    * `PuzzleBlockPrototype`, `PuzzlePreset`, `CustomizerPuzzleMapping`: конструктор SVG-пиктограмм для отчёта пресса.

3. **`apps.orders` (Управление заказами и складом):**
    * `Order` → `OrderItemsGroup` → `OrderItem`: поддержка поэтапного запуска в производство волнами/партиями
      (`batch_number`, `batch_date`), раздельного монтажа (`is_split_installation`: Фаза 1 — коробки, Фаза 2 — полотна)
      и флага `is_special_detail` (*פרט מיוחד*).
    * `GroupSpecification`: сохраняемые пресеты групп для быстрого тиражирования типовых позиций.
    * `OrderWarehouseSlip` / `OrderWarehouseItem`: нумерованные ведомости комплектации склада (`DRAFT` / `LOCKED`) с
      погрупповой блокировкой.

4. **`apps.production` (Производственное ядро, ЧПУ, печать и цех):**
    * `engine/`: детерминированный расчёт `OrderSpec`.
    * `cnc/`: генерация управляющих кодов QR, программ `.pgm` для SCM Accord, XML для Mecal и сборка библиотек ЧПУ.
    * `labels/` + `label_printing.py`: генерация `DoorLabel` и печать через BarTender 2016 (`PrintDrop`).
    * `reports/`: реестр отчётов станций (`ReportRegistry`).
    * `tracking_services.py` / `order_tracking_service.py`: сканирование QR на станциях, контроль пропусков этапов и
      ручная диспетчеризация.
    * `help_views.py`: встроенный центр помощи `/help/` с рендерингом Markdown, оглавлением, поиском и копированием
      JSON.

---

## 3. Расчётное ядро (`apps/production/engine/`)

Оркестратор `OrderSpecEngine.execute(order, items, phase, save_labels)` выполняет расчёт в один проход поверх
предзагруженного справочного кэша `OrderReferenceCache` (устраняет N+1 запросы):

```text
[OrderReferenceCache.load_for_order]
        │
        ▼  (для каждой активной позиции заказа)
  1. init_item_state          ──► Валидация проёма/направления, загрузка правил и BOM
        │  [hook: on_init]    ──► DoubleDoorPlugin (10), WoodEdgePlugin (20)
        ▼
  2. calculate_geometry       ──► Внутренний проём, полотна (вкл. трапецию), пресс (шаг 0.5 см), раскрой
        │  [hook: on_geometry]──► WoodEdgePlugin пересчитывает заготовки пресса
        ▼
  3. [hook: on_before_bom]
     calculate_bom            ──► Подмены Material.substitutes по тегам, bom_overrides, подбор
        │                         листов и коробок (в Фазе 1 наличники casing пропускаются)
        │  [hook: on_bom]     ──► WoodEdgePlugin заменяет PVC-кант на деревянный кант
        ▼
  4. calculate_hardware       ──► Замок, режим (WC/CYLINDER/KEY), цилиндр, ручка, петли,
        │                         JSON-подмены Hardware.substitutes, высоты на полотне и коробке
        ▼
  5. calculate_routing        ──► Флаг edge_shape, станции маршрута, лимиты Essepigi -> Accord,
        │                         перевод ТОЛЬКО наклейки 2 в ACCORD_CUSTOM при פרט מיוחד
        ▼
  6. calculate_visuals        ──► Сборка SVG-блоков (face + sandwich) и applied_presets
        │
        ▼  (после прохода по батчу)
  7. align_batch_lock_heights ──► Выравнивание высот замков соседних дверей в батче (tolerance)
        │
        ▼  (только в Фазе 2)
  8. DoorLabelGenerator       ──► Черновики этикеток, проверка ЧПУ-макросов и пакетная запись
```

### Хранение снимков спецификации (`spec_gateway.py`)

* `TechnicalSpecService` хранит все рассчитанные спецификации в таблице `OrderSpecificationSnapshot` (`PHASE1` /
  `PHASE2`) с сохранением истории версий.
* При наличии хотя бы одной ошибки (`spec.errors`) запись снимка и перезапись `DoorLabel` блокируются
  (`OrderValidationError`).

---

## 4. Интеграция с ЧПУ и печатью (`cnc/` и `labels/`)

### Драйверы станков (`MachineRegistry`)

* **`ESSEPIGI` (`EssepigiDriver`):** формирует 33-полевую CSV-строку для QR-кода (размеры в мм, фальц, направление
  `0=L / 1=R` с инверсией пассивной створки, замок, петли, `Machining 1` для обгонки/гравировки и `Machining 2..10` для
  кастомизаторов).
* **`ACCORD_STD` / `ACCORD_CUSTOM` (`AccordDriver`):**
    * В режиме библиотеки (`ACCORD_STD`) строит путь `\FAM\<lock>\<hinge>\FAM_<lock>_<hinge>_<side>.pgm` с параметрами
      `DX`, `DY`, `DZ`, `bDY` (трапеция), `lock`, `h1..h5`, `en` и парами `key=value` кастомизаторов.
    * Поддерживает сборку готовых ZIP-библиотек `.pgm` (`MachineLibraryService`, интерфейс `/production/cnc-library/`).
    * При включённом флаге `פרט מיוחד` переводит **только наклейку 2 (фурнитура)** в режим `ACCORD_CUSTOM`
      (`\PROJECTS\<order_number>\g<group_id>_<side>.pgm`), оставляя обгонки 0 и 1 в стандартном маршруте.
* **`MECAL` (`MecalDriver`):** генерация XML-файлов (`hinges.xml`, `lock.xml`) для алюминиевых профилей.

### Типы этикеток (`DoorLabel`) и печать BarTender

* **Тип `0` (`PRE_ROUGHING`):** предварительная обгонка (генерируется только при наличии скрытого деревянного канта
  `is_hidden_wood_edge`).
* **Тип `1` (`ROUGHING`):** чистовая обгонка периметра (`PerimeterRoutingFile`).
* **Тип `2` (`FINISHING`):** присадка фурнитуры (замок, петли, гравировка фасада, кастомизаторы).
* `label_printing.py` формирует UTF-8 CSV с BOM и атомарно записывает его (`.part` → `.csv`) в сетевой каталог
  `BARTENDER_DROP_DIR`, отслеживая подтверждение в `Done/` или ошибку в `Error/`.
* Киоск торцевых этикеток (`edge_label_kiosk_view` / `edge_label_lookup_api`) позволяет оператору кромкооблицовочного
  станка быстро найти дверь по номеру заказа и маркировке.

---

## 5. Цеховой трекинг и контроль маршрута

* При запуске заказа/батча `StationTrackingService.initialize_items_progress` создаёт записи `ItemStationProgress` по
  индивидуальному маршруту каждой двери (`route_station_ids`).
* Сканер штрихкодов (`process_barcode_scan`) принимает 3 формата:
    1. `{order_number};{station_code};{batch_number}` — закрытие всей партии на станции;
    2. `{order_number};{mark};{station_code}` — закрытие одной двери на станции;
    3. `{order_number};{station_code}` — закрытие всех активных партий заказа на станции (совместимость).
* Каждое сканирование и ручное действие диспетчера (`OrderTrackingService.apply_station_action`) логируется в
  `StationScanAuditLog`. Система автоматически подсвечивает пропущенные станции (`is_bypassed`), если дверь отметилась
  на более позднем этапе маршрута.