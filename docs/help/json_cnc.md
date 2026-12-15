# Единая структура JSON (`params`) для CNC и наклеек

Все три таблицы производственных данных (`CustomizerProductionData`, `FrontProductionData`, `PerimeterProductionData`) используют **одинаковую иерархию и одинаковый набор ключей**.

---

## 1. Иерархия и приоритет (от частного к общему)

При расчёте параметры объединяются сверху вниз — более частный уровень переопределяет более общий:

1. `machines.<MACHINE>.by_family.<family>`
2. `machines.<MACHINE>`
3. `by_family.<family>`
4. Корень JSON

* `ACCORD_CUSTOM` автоматически наследует настройки из `machines.ACCORD_STD`, если в нём не указано своё значение.
* Словари `by_param`, `modifiers` и `flags` **объединяются рекурсивно**: можно задать `label` один раз в корне, а в секциях станков дописать только машинные `name` / `value` / `suffix`.
* В `by_family` можно перечислять несколько семейств через запятую: `"f03,f07": { "z": 1.2 }`.

---

## 2. Справочник ключей

| Ключ | Где используется | Описание |
|---|---|---|
| `enabled` | Везде | `true` / `false` — включить или отключить макрос для станка/семейства. |
| `name` | Везде | Имя макроса (Essepigi / обгонки / фронты) или имя параметра до `=` (Accord). Если не задан — берётся `file_name`. |
| `value` | Кастомизаторы | Статическое значение (Accord: `name=value`; Essepigi: доклеивается к `name` или подставляется в `{value}`). |
| `suffix` | Кастомизаторы | Статический суффикс к целевому макросу. |
| `target` | Кастомизаторы | `"self"` (по умолчанию), `"lock"` или `"hinge"` — к какому макросу применяются суффиксы/подписи. |
| `label` | Кастомизаторы | Базовое название на наклейке (переопределяет `label_name` и название кастомизатора). |
| `by_param` | Кастомизаторы | Правила по закрытым спискам `par1..par5`: `"raw"` или `{ "<key>": Effect }`. |
| `modifiers` | Везде | Правила по условиям двери и фурнитуры (`outward`, `double_door`, `paint`, `handle:<trait>`): `{ "<cond>": Effect }`. |
| `flags` | Кастомизаторы | Булевы флаги движка (например, `{"extra_hinge": true}`). |
| `slot` | `ESSEPIGI` | Номер слота Machining (`2`–`10`). Если не указан — первый свободный из `2`–`6`. |
| `z` | `ESSEPIGI` | Координата Z в см для замков и петель. |

### Объект `Effect` (единый для `by_param` и `modifiers`)

Все поля опциональны:
```json
{
  "name": "полная замена имени макроса",
  "value": "динамическое значение (Accord: key=val; Essepigi: доклейка или {value})",
  "suffix": "суффикс к имени макроса",
  "label": "короткий текст на наклейку (дописывается к базовому label)",
  "label_override": "полная замена всей строки кастомизатора на наклейке",
  "order": 10
}
```
Порядок склейки (`order`): по умолчанию `10` для `by_param`, `50` для `modifiers` (меньше = левее).

---

## 3. Готовые шаблоны

### Замок (`CustomizerProductionData`)
`file_name`: `l_mag`
```json
{
  "by_param": {
    "par1": {
      "cylinder_40x40": { "suffix": "_cyl", "label": "צילינדר" },
      "key":            { "suffix": "_key", "label": "מפתח" }
    }
  },
  "modifiers": {
    "handle:small_rosette": { "suffix": "_19", "order": 5 },
    "outward":              { "suffix": "_out", "label": "החוצה" }
  },
  "machines": {
    "ESSEPIGI": {
      "z": 0.4,
      "by_family": {
        "f03,f07": { "z": 1.2 }
      }
    }
  }
}
```

Отдельный кастомизатор, добавляющий суффикс к замку (например, подготовка):
```json
{
  "target": "lock",
  "suffix": "_xx",
  "label": "הכנה מיוחדת",
  "order": 20
}
```

### Петли (`CustomizerProductionData`)
`file_name`: `cemom`
```json
{
  "machines": {
    "ESSEPIGI": {
      "z": 0.4,
      "modifiers": {
        "paint": { "suffix": "_p" }
      },
      "by_family": {
        "f03,f07": { "z": 1.2 }
      }
    }
  }
}
```

Кастомизатор дополнительной петли:
```json
{
  "flags": {
    "extra_hinge": true
  }
}
```

### Окна и прочие кастомизаторы (`CustomizerProductionData`)

Пример `חלון לונדון` (короткие подписи на наклейке + разные форматы для Essepigi и Accord):
`file_name`: *(пусто)*
```json
{
  "label": "חלון לונדון",
  "by_param": {
    "par1": {
      "1p":  { "label": "1P" },
      "1pc": { "label": "1P אטום" },
      "2p":  { "label": "2P" },
      "2pc": { "label": "2P אטום" }
    }
  },
  "machines": {
    "ESSEPIGI": {
      "slot": 2,
      "by_param": {
        "par1": {
          "1p":  { "name": "w_1p" },
          "1pc": { "name": "w_1p" },
          "2p":  { "name": "w_2p" },
          "2pc": { "name": "w_2p" }
        }
      }
    },
    "ACCORD_STD": {
      "name": "window",
      "by_param": {
        "par1": {
          "1p":  { "value": "1" },
          "1pc": { "value": "1" },
          "2p":  { "value": "2" },
          "2pc": { "value": "2" }
        }
      }
    }
  }
}
```
Результат для `2p`:
* **Наклейка:** `חלון לונדון 2P`
* **Essepigi:** `w_2p` в слот `Machining 2`
* **Accord:** `window=2`

Сквозная передача значения опции (`"raw"`, например решётка `tris`):
```json
{
  "by_param": {
    "par1": "raw"
  },
  "machines": {
    "ESSEPIGI":   { "name": "tris_", "slot": 3 },
    "ACCORD_STD": { "name": "tris" }
  }
}
```

### Фронты (`FrontProductionData`)
`file_name`: `fnt7`
```json
{
  "machines": {
    "ESSEPIGI":   { "name": "fnt7" },
    "ACCORD_STD": { "name": "7" }
  },
  "by_family": {
    "f04": { "name": "fnt7_f04" }
  }
}
```

### Обгонки (`PerimeterProductionData`)
`file_name`: `perim_std`
```json
{
  "machines": {
    "ESSEPIGI":   { "name": "p_std" },
    "ACCORD_STD": { "name": "perim_std.pgm" }
  },
  "modifiers": {
    "double_door": { "suffix": "_dbl" }
  }
}
```

---

## 4. Как формируется текст на наклейке

1. Если у выбранной опции или активного модификатора указан `label_override` → печатается ровно он.
2. Если указан `label` → печатается `<базовый label> <label опций/модификаторов>` (длинная автоподстановка `(параметр: значение)` не добавляется).
3. Если `label` не указан → остаётся формат по умолчанию: `<Название> (<параметр>: <значение>)`.