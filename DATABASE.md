# Схема базы данных SBProduction

Актуальное описание таблиц, связей, ключевых полей и форматов JSON-структур по всем приложениям проекта (`accounts`,
`catalog`, `engineering`, `orders`, `production`).

> **Правило единиц измерения:** все линейные размеры, толщины, зазоры и высоты в таблицах и JSON-полях хранятся строго
> **в сантиметрах (см)**.

---

## 1. Схема связей между приложениями (ER-обзор)

```
┌────────────────────────────────────────────────────────────────────────────┐
│                                 catalog                                    │
│  ProductType ──< ProductFamily ──< ProductModel >── Series ──< Front       │
│                         │               │                                  │
│                         │               ├──< Customizer (par1..5, JSON)    │
│                         ▼               ├──< Material (substitutes JSON)   │
│  MachiningFeature <── Hardware (substitutes JSON, rule_tag, par1..3)       │
└─────────────────────────┬───────────────┬──────────────────────────────────┘
                          │               │
                          ▼               ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                               engineering                                  │
│  ProductEngineeringRule (1:1 ProductFamily, JSON rules)                    │
│  BOM (1:1 ProductModel) ──> Material / Hardware / PuzzlePreset             │
│  LockStandardHeight / HingeStandardHeight (M2M ProductFamily & Hardware)   │
│  ProductionRoute ──< ProductionRouteStep >── ProductionStation             │
│  HardwareMacroFile / CustomizerMacroFile / FrontEngravingFile / Perimeter  │
└─────────────────────────────────────────┬──────────────────────────────────┘
                                          │
                                          ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                                  orders                                    │
│  Order ──< OrderItemsGroup (batch_number, split, special_detail)           │
│    │             │                                                         │
│    │             ├──< OrderItemsGroupCustomizer (par1..5)                  │
│    │             └──< OrderItem (width, height, direction, opening...)     │
│    │                                                                       │
│    ├──< OrderWarehouseSlip (DRAFT/LOCKED) ──< OrderWarehouseItem           │
│    └──< OrderChangeLog                                                     │
└─────────────────────────────────────────┬──────────────────────────────────┘
                                          │
                                          ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                                production                                  │
│  OrderSpecificationSnapshot (PHASE1 / PHASE2 JSON)                         │
│  DoorLabel (label_type 0/1/2, leaf_role, cnc_command, print_count)         │
│  ItemStationProgress (PENDING / IN_PROGRESS / COMPLETED / SKIPPED)         │
│  StationScanAuditLog / OrderStationNote / StationDailySheetLog             │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Приложение `catalog` — Каталог, материалы, фурнитура и кастомизаторы

### 2.1. Иерархия продукции

| Модель          | Таблица БД              | Ключевые поля                                                                                                                                                                                                           | Назначение и бизнес-логика                                                                                                                                            |
|:----------------|:------------------------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|:----------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `ProductType`   | `catalog_producttype`   | `code` (unique), `name` (unique), `description`, `active`                                                                                                                                                               | Верхний уровень каталога (*משפחת מוצרים* в продажах).                                                                                                                 |
| `ProductFamily` | `catalog_productfamily` | `product_type` (FK), `code` (unique), `name`, `has_door`, `has_frame`, `has_handle`, `supports_split_installation`, `allowed_direction` (`BOTH`/`IN_ONLY`/`OUT_ONLY`), `default_value_for_frame`, `thickness`, `active` | Конструктивный тип двери (*דגם* в продажах). Определяет состав комплекта, поддержку раздельного монтажа (Фаза А/Б) и допустимое направление открывания.               |
| `Series`        | `catalog_series`        | `code` (unique), `name` (unique), `description`, `active`                                                                                                                                                               | Дизайнерская линейка (`AQUA`, `LINEA`, `CORE`, `PRIME`, `NOBLE`, `MONOLITH`, `HERITAGE`).                                                                             |
| `Front`         | `catalog_front`         | `series` (FK), `code`, `name`, `finish_type` (`PAINT`/`NO_PAINT`/`FORMICA`), `active`                                                                                                                                   | Вариант отделки/фрезеровки фасада внутри серии. `finish_type` определяет, проходит ли полотно покраску.                                                               |
| `ProductModel`  | `catalog_productmodel`  | `code` (unique), `name`, `product_family` (FK), `series` (FK), `parent_model` (FK self, nullable), `required_customizers` (M2M `Customizer`), `active`                                                                  | Уникальное пересечение `ProductFamily × Series` (*תת-דגם*). Если у модели нет своего `BOM`, наследует `effective_bom` и обязательные кастомизаторы от `parent_model`. |

### 2.2. Материалы, фурнитура и кастомизаторы

| Модель             | Таблица БД                 | Ключевые поля                                                                                                                                                                                                                                                                                                                             | Назначение и бизнес-логика                                                                                                                                                                                   |
|:-------------------|:---------------------------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|:-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `Color`            | `catalog_color`            | `name`, `code`, `description`, `active`                                                                                                                                                                                                                                                                                                   | Справочник цветов/оттенков для коробок, материалов и фурнитуры.                                                                                                                                              |
| `Material`         | `catalog_material`         | `sku` (unique), `name`, `common_name`, `material_type`, `thickness`, `length`, `width`, `color` (FK), `price_per_unit`, `unit_of_measure`, `substitutes` (JSON)                                                                                                                                                                           | Листы, коробки, наличники, наполнители, канты и профили. Группировка по `common_name` + `color` используется для автоподбора форматов листов и толщины коробок.                                              |
| `Hardware`         | `catalog_hardware`         | `sku` (unique), `name`, `role` (`LOCK`/`CYLINDER`/`HANDLE`/`HINGE`/`OTHER`), `common_name`, `color` (FK), `machining_feature` (FK), `rule_tag`, `par1..3` (`label`/`value`/`desc`), `substitutes` (JSON), `is_warehouse_item`, `product_types` (M2M), `product_families` (M2M), `product_models` (M2M), `components` (M2M self), `active` | Справочник фурнитуры. Поле `rule_tag` управляет расчётом для склада (`STANDARD`, `MATCH_LEAF_WIDTH`, `MATCH_LEAF_HEIGHT`, `PERIMETER_METERS`, `HEIGHT_METERS`, `ONLY_IF_*`, `BUNDLE`, `CONDITIONAL_BUNDLE`). |
| `MachiningFeature` | `catalog_machiningfeature` | `code` (unique), `name`, `affects_role`                                                                                                                                                                                                                                                                                                   | Признак особой ЧПУ-обработки для подмены файла макроса замка или петель (`HardwareMacroFile`).                                                                                                               |
| `Customizer`       | `customizers`              | `code` (unique), `name`, `tag`, `plugin_code`, `hidden_in_sales`, `outward_replacement` (FK self), `hardware` (FK), `bom_overrides` (JSON), `product_types` (M2M), `product_families` (M2M), `product_models` (M2M), `par1..5` (`label`/`required`/`value`/`hint`/`options`), `active`                                                    | Опции и модификаторы заказа. Списки `parN_options` задаются в формате `KEY:תווית` или `SKU=מק"ט:תווית`.                                                                                                      |

#### Форматы JSON в приложении `catalog`

* **`Material.substitutes` и `Hardware.substitutes` (`SubstitutesMixin`):**
  ```json
  {
    "outward": "pfl44",
    "double_door": "edge_beech_hidden_1_7",
    "door_closer": "hrdw_hinge_heavy",
    "door_closer:STD": "hrdw_hinge_heavy_std"
  }
  ```
  Ключи — теги кастомизаторов или системные условия (`outward`, `double_door`) в нижнем регистре; значения — `SKU`
  заменяющего элемента. Приоритет для фурнитуры: `"<условие>:<код_ProductFamily>"` → `"<условие>"`.

* **`Customizer.bom_overrides`:**
  ```json
  {
    "materials": {
      "filling": "SKU_материала",
      "casing": "SKU_наличника",
      "edge": ""
    },
    "pictograms": {
      "filling_preset": "Точное имя PuzzlePreset"
    }
  }
  ```
  Пустая строка `""` удаляет материал или пресет из `effective_bom`.

---

## 3. Приложение `engineering` — Инженерия, BOM, стандарты и ЧПУ

| Модель                        | Таблица БД                               | Ключевые поля                                                                                                                                                                                                                                                                                                     | Назначение и бизнес-логика                                                                                                                                   |
|:------------------------------|:-----------------------------------------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|:-------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `ProductEngineeringRule`      | `engineering_product_rules`              | `product_family` (1:1), `rules` (JSON)                                                                                                                                                                                                                                                                            | Конструктив семейства (толщина, зазоры, `rebate`, припуск пресса, лимиты `cnc_limits`, раскрой `cut_coefficients` и переопределения по сериям в `"models"`). |
| `BOM`                         | `production_bom`                         | `product` (1:1 `ProductModel`), слоты материалов (`covering`, `base`, `filling`, `panel_frame`, `edge`, `casing`, `frame`, `profile1..3`, `other1..5` + поля `*_consumption`), пресеты (`filling_preset`, `panel_frame_preset`, `base_preset`, `covering_preset`), фурнитура (`lock`, `hinges`, `additional` M2M) | Базовая спецификация материалов, норм расхода, фурнитуры и пиктограмм пазла для модели.                                                                      |
| `LockStandardHeight`          | `production_lockstandardheight`          | `product_families` (M2M), `locks` (M2M), `base_door_height`, `base_lock_height`, `step`, `alignment_tolerance`                                                                                                                                                                                                    | Правило расчёта высоты замка (положительное значение — от верха полотна, отрицательное — от низа) и допуск выравнивания высот в пределах партии.             |
| `HingeStandardHeight`         | `production_hingestandardheight`         | `product_families` (M2M), `hinges` (M2M), `min_height`, `max_height`, `value1..5`, `hinge_count` (auto)                                                                                                                                                                                                           | Таблица количества и высот петель в зависимости от диапазона высоты полотна.                                                                                 |
| `ProductionStation`           | `production_productionstation`           | `code` (unique), `name` (unique), `order`, `target_machine`, `alternative_station` (FK self), `specification_type` (`0`, `1`, `2`, `3`, `10`), `report_handler`, `template_name`, `is_phase1`, `active`                                                                                                           | Справочник производственных участков. Определяет привязку к станку ЧПУ, замену при выходе за габариты, тип наклейки/отчёта и принадлежность к Фазе 1.        |
| `ProductionRoute`             | `production_productionroute`             | `name`, `products` (M2M `ProductModel`), `active`                                                                                                                                                                                                                                                                 | Маршрут изготовления для списка моделей.                                                                                                                     |
| `ProductionRouteStep`         | `production_productionroutestep`         | `route` (FK), `station` (FK), `order`                                                                                                                                                                                                                                                                             | Упорядоченный шаг маршрута.                                                                                                                                  |
| `CustomizerProductionStation` | `production_customizerproductionstation` | `customizer` (FK), `station` (FK), `force_alternative_machine`                                                                                                                                                                                                                                                    | При `False` — добавляет доп. станцию в маршрут; при `True` — принудительно переводит дверь на `alternative_station`.                                         |
| `CustomizerMacroFile`         | `production_customizermacrofile`         | `customizer` (1:1), `file_name`, `params` (JSON), `description`                                                                                                                                                                                                                                                   | Связь кастомизатора с макросом ЧПУ или суффиксом замка (`lock_suffix`, `lock_suffix_by_param`, `value_params`, `param_map`).                                 |
| `HardwareMacroFile`           | `production_hardwaremacrofile`           | `file_name` (unique), `hardware` (M2M), `machining_feature` (FK), `door_families` (M2M), `label_name`, `params` (JSON)                                                                                                                                                                                            | Файл макроса для замков/петель или правило суффикса замка для особых ручек.                                                                                  |
| `PerimeterRoutingFile`        | `production_perimeterroutingfile`        | `file_name` (unique), `doors` (M2M `ProductFamily`), `rebate`, `params` (JSON)                                                                                                                                                                                                                                    | Файл обгонки периметра полотна (`Machining 1` для наклеек 0 и 1) и флаг наличия четверти (`rebate`).                                                         |
| `FrontEngravingFile`          | `production_frontengravingfile`          | `front` (1:1), `file_name` (unique), `params` (JSON)                                                                                                                                                                                                                                                              | Файл фрезеровки рисунка фасада (`Machining 1` для наклейки 2).                                                                                               |
| `PuzzleBlockPrototype`        | `production_puzzleblockprototype`        | `code` (unique), `name`, `fill_type` (`SOLID`/`PATTERN`), `fill_color`, `pattern_svg`, `border_color`, `border_width`, `border_dasharray`, `opacity`                                                                                                                                                              | Визуальный примитив (цвет или SVG-паттерн) для конструктора схем пресса.                                                                                     |
| `PuzzlePreset`                | `production_puzzlepreset`                | `name` (unique), `description`, `blocks_config` (JSON list/dict)                                                                                                                                                                                                                                                  | Шаблон раскладки блоков (`face` и `sandwich`) с параметрическими формулами (`H`, `W`, `p1..p5`).                                                             |
| `CustomizerPuzzleMapping`     | `production_customizerpuzzlemapping`     | `customizer` (1:1), `preset` (FK)                                                                                                                                                                                                                                                                                 | Привязка пиктограммы пазла к кастомизатору.                                                                                                                  |

#### Формат JSON `ProductEngineeringRule.rules`

```json
{
  "thickness": 6.0,
  "frame_inner_width_reduction": 5.0,
  "frame_inner_height_reduction": 2.5,
  "leaf_top_clearance": 0.3,
  "leaf_bottom_clearance": 0.6,
  "leaf_side_clearance": 0.6,
  "double_leaf_overlap": 0.8,
  "rebate": 1.1,
  "press_allowance": 1.0,
  "cnc_limits": {
    "essepigi_min_w": 60.0,
    "essepigi_max_w": 100.0,
    "essepigi_min_h": 180.0,
    "essepigi_max_h": 245.0
  },
  "cut_coefficients": {
    "exterior_panel": {
      "width_delta": -2.9,
      "height_delta": -1.4
    },
    "interior_panel": {
      "width_delta": -0.5,
      "height_delta": -0.3
    },
    "alucobond": {
      "width_delta": -12.8,
      "height_delta": -6.5
    },
    "rail_delta": -12.7
  },
  "models": {
    "LINEA": {
      "thickness": 5.0
    }
  }
}
```

---

## 4. Приложение `orders` — Заказы, позиции, шаблоны и складские ведомости

| Модель                         | Таблица БД                         | Ключевые поля                                                                                                                                                                                                                                                                                                                                                                                                                                | Назначение и бизнес-логика                                                                                                                                                                |
|:-------------------------------|:-----------------------------------|:---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|:------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `Order`                        | `orders`                           | `order_number` (unique), `customer`, `status` (`OrderStatus`), `production_start_date`, `completion_date`, `painting_completion_date`, `series` (FK), `front` (FK), `handle` (FK), `is_frames_to_paint`, `is_door_inside_different_color`, `color_panel_outside`, `color_panel_inside`, `color_frames`, `warehouse_state` (`0`/`1`/`2`), `warehouse_notes`, `current_batch`, `created_at`                                                    | Шапка заказа. Даты окончания производства и покраски автоматически рассчитываются по израильскому производственному календарю (`+10` и `+20` рабочих дней).                               |
| `OrderItemsGroup`              | `order_items_groups`               | `order` (FK), `batch_number`, `batch_date`, `production_state` (`NEW`/`WAITING`/`IN_PRODUCTION`/`COMPLETED`/`CANCELED`), `quantity`, `product` (FK `ProductModel`), `series` (FK), `front` (FK), `basic_color_frames` (FK `Material`), `panel_paint_option`, `is_door_inside_different_color`, `color_panel_outside`, `color_panel_inside`, `frame_paint_option`, `color_frames`, `is_split_installation`, `is_special_detail`, `has_handle` | Группа однотипных дверей/коробок в заказе. Управляет партией выпуска (`batch_number`), флагом раздельного монтажа и переводом присадки фурнитуры в `ACCORD_CUSTOM` (`is_special_detail`). |
| `OrderItemsGroupCustomizer`    | `orders_orderitemsgroupcustomizer` | `group` (FK), `customizer` (FK), `par1..5`                                                                                                                                                                                                                                                                                                                                                                                                   | Выбранные для группы кастомизаторы и значения их параметров.                                                                                                                              |
| `OrderItem`                    | `order_items`                      | `group` (FK), `state` (`ACTIVE`/`CANCELED`), `mark`, `width`, `width_bottom`, `height`, `wall`, `direction` (`L`/`R`), `opening` (`IN`/`OUT`), `bottom_correction`, `place`, `comment`, `custom_lock_height`, `custom_hinge1..5`, `sketch`                                                                                                                                                                                                   | Конкретное изделие в заказе со сквозной маркировкой `mark` и индивидуальными размерами/высотами.                                                                                          |
| `GroupSpecification`           | `group_specifications`             | `name`, `product` (FK), `series` (FK), `front` (FK), `basic_color_frames` (FK), настройки покраски, `is_split_installation`, `is_special_detail`, `quantity`, `created_by` (FK)                                                                                                                                                                                                                                                              | Сохранённый шаблон группы для повторного использования в новых заказах.                                                                                                                   |
| `GroupSpecificationCustomizer` | `group_specification_customizers`  | `specification` (FK), `customizer` (FK), `par1..5`                                                                                                                                                                                                                                                                                                                                                                                           | Кастомизаторы сохранённого шаблона группы.                                                                                                                                                |
| `OrderWarehouseSlip`           | `orders_orderwarehouseslip`        | `order` (FK), `number`, `state` (`DRAFT`/`LOCKED`), `version`, `groups` (M2M `OrderItemsGroup`), `notes`, `locked_at`, `locked_by` (FK), `print_count`, `last_printed_at`                                                                                                                                                                                                                                                                    | Нумерованная ведомость комплектации склада на выбранный набор групп заказа.                                                                                                               |
| `OrderWarehouseItem`           | `order_warehouse_items`            | `order` (FK), `slip` (FK), `category` (`LOCKS`/`HANDLES`/`HINGES`/`OTHER`), `common_name`, `hardware` (FK), `name`, `sku`, `color_name`, `is_color_required`, `quantity`, `comment`, `sort_order`                                                                                                                                                                                                                                            | Строка комплектации в ведомости склада (с агрегацией количества, длин гильотин и погонажа уплотнителей).                                                                                  |
| `OrderChangeLog`               | `orders_orderchangelog`            | `order` (FK), `user` (FK), `timestamp`, `field_name`, `old_value`, `new_value`                                                                                                                                                                                                                                                                                                                                                               | Журнал изменений ключевых полей и статусов заказа.                                                                                                                                        |

---

## 5. Приложение `production` — Снимки спецификаций, этикетки и цеховой трекинг

| Модель                       | Таблица БД                              | Ключевые поля                                                                                                                                                                                                                                                                                                  | Назначение и бизнес-логика                                                                                   |
|:-----------------------------|:----------------------------------------|:---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|:-------------------------------------------------------------------------------------------------------------|
| `OrderSpecificationSnapshot` | `production_orderspecificationsnapshot` | `order` (FK), `snapshot_type` (`PHASE1`/`PHASE2`), `spec_data` (JSON), `created_at`, `created_by` (FK)                                                                                                                                                                                                         | Версионированное хранилище рассчитанных спецификаций (`OrderSpec`) по этапам производства.                   |
| `DoorLabel`                  | `production_doorlabel`                  | `order` (FK), `order_item` (FK), `label_type` (`0`=PRE_ROUGHING, `1`=ROUGHING, `2`=FINISHING), `leaf_role` (`SINGLE`/`ACTIVE`/`PASSIVE`), `target_machine`, `cnc_command`, `cnc_program_path`, `dimensions_display`, `lock_display`, `hinges_display`, `customizers_summary`, `print_count`, `last_printed_at` | Производственные этикетки с готовыми командами для ЧПУ и QR-кодами; экспортируются в CSV для BarTender 2016. |
| `ItemStationProgress`        | `production_itemstationprogress`        | `item` (FK `OrderItem`), `station` (FK `ProductionStation`), `sequence`, `status` (`PENDING`/`IN_PROGRESS`/`COMPLETED`/`SKIPPED`), `completed_at`, `completed_by` (FK), `source` (`SCANNER`/`MANUAL`/`AGENT`)                                                                                                  | Пооперационный прогресс прохождения каждой двери по станциям её индивидуального маршрута.                    |
| `StationScanAuditLog`        | `production_stationscanauditlog`        | `raw_payload`, `station_code`, `order_number`, `batch_number`, `item_mark`, `source`, `is_success`, `message`, `created_at`, `created_by` (FK)                                                                                                                                                                 | Полный аудит всех сканирований штрихкодов на терминалах и ручных диспетчерских операций.                     |
| `OrderStationNote`           | `production_orderstationnote`           | `order` (FK), `station` (FK), `comment`, `updated_at`, `updated_by` (FK)                                                                                                                                                                                                                                       | Примечания для конкретной станции по заказу (выводятся в шапке сменных отчётов).                             |
| `StationDailySheetLog`       | `production_stationdailysheetlog`       | `station` (FK), `work_date`, `orders_count`, `doors_count`, `printed_at`, `printed_by` (FK)                                                                                                                                                                                                                    | Журнал печати ежедневных сменных заданий по участкам.                                                        |