"""
Одноразовый скрипт импорта фронтов (Front) и их CNC-макросов гравировки (FrontProductionData).

Запуск из корня проекта (с активированным venv):
    python import_fronts.py

Повторный запуск безопасен (используется update_or_create по полю code).
Если нужно привязать все импортируемые фронты к конкретной серии,
укажи её code в DEFAULT_SERIES_CODE ниже (иначе возьмётся первая серия в БД).
"""

import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "SBProduction.settings")
django.setup()

from django.db import transaction
from apps.catalog.models import Front, Series
from apps.engineering.models import FrontProductionData

# Укажи код существующей серии (например, "AQUA") или оставь None — возьмётся первая серия из БД
DEFAULT_SERIES_CODE = None

# Формат: (code, name, macro_file_name)
FRONTS = [
    ('n_arcs_h_x2', 'שתי קשתות ניקל צד צירים', 'N_arcs_H_x2'),
    ('n_arcs_l_x2', 'שתי קשתות ניקלצד מנעול', 'N_arcs_L_x2'),
    ('n_trio_h_strwy', 'טריו ניקל מדורג צד צירים', 'N_trio_H_strwy'),
    ('n_trio_h', 'טריו ניקל צד צירים', 'N_trio_H'),
    ('n_waves', 'שני גלים ניקל', 'N_waves'),
    ('g_ladder', 'חריטת סולם', 'G_ladder'),
    ('g_quatro', 'חריטת קווטרו', 'G_quatro'),
    ('g_2p_6mm', 'חריטה 2P 6ממ', 'G_2P_6mm'),
    ('g_2p_15mm', 'חריטה 2P 15ממ', 'G_2P_15mm'),
    ('g_2p_30mm', 'חריטה 2P 30ממ', 'G_2P_30mm'),
    ('g_2px2_6mm', 'חריטה 2P 6ממ כפול', 'G_2Px2_6mm'),
    ('g_1p_6mm', '6ממ 1P חריטה', 'G_1P_6mm'),
    ('g_18_4mm', "18 חריצים רוחב 4ממ' חריטה", 'G_18_4mm'),
    ('n_lock_2', 'שני ניקלים רוחב מעל ומתחת למנעול', 'N_Lock_2'),
    ('n_lock_3', 'טריו ניקלים רוחבי ידית', 'N_Lock_3'),
    ('g_1p_30mm', 'חריטה 1P 30 מ"מ', 'G_1P_30mm'),
    ('n_sides', 'ניקל צדדים', 'N_sides'),
    ('g_arc_quatro', 'קשת+קוואטרו חריטה', 'G_arc_quatro'),
    ('n_arc_quatro', 'קשת ניקל+קוואטרו ניקל', 'N_arc_quatro'),
    ('g_3p_15mm', '15 מ"מ 3P חריטה', 'G_3P_15mm'),
    ('n_lock_2_2', 'ניקל מעל ומתחת למנעול', 'N_Lock_2'),
    ('n_quatro3', 'ניקל מחולק ל-4 שדות', 'N_quatro3'),
    ('n_waves_x1', 'גל ניקל אחד', 'N_waves_x1'),
    ('wood_baguette_thin', 'סרגלי בוק 2P דקים', 'Wood_baguette_thin'),
    ('n_trio_lock_strwy', 'טריו ניקל מדורג צד ידית', 'N_trio_lock_strwy'),
    ('n_line_l', 'ניקל 1 צד מנעול', 'N_line_L'),
    ('g_quatro_eq', 'חריטת קווטרו', 'G_quatro_eq'),
    ('n_quatro_eq', 'ניקל קווטרו', 'N_quatro_eq'),
    ('g_trio_l', 'חריטה טריו צד מנעול', 'G_trio_L'),
    ('g_sides', 'חריטה צדדים', 'G_sides'),
    ('g_quatro_x1', 'חריטת קווטרו*1', 'G_quatro_x1'),
    ('n_arcs_h_x1', 'קשת אחת ניקל צד צירים', 'N_arcs_H_x1'),
    ('smart_6mm', '2P SMART', 'SMART_6mm'),
    ('n_arcs_l_x1', 'קשת אחת ניקל צד ידית', 'N_arcs_L_x1'),
    ('n_duo_l', 'דואו ניקל צד מנעול', 'N_duo_L'),
    ('g_3p_30mm', '30 מ"מ 3P חריטה', 'G_3P_30mm'),
    ('g_1p_15mm', 'חריטה 1P 15 מ"מ', 'G_1P_15mm'),
    ('g_arcs_h_x2', 'חריטה שתי קשתות צד צירים', 'G_arcs_H_x2'),
    ('g_lock_2', 'חריטה שני פסים רוחב מעל ומתחת למנעול', 'G_Lock_2'),
    ('g_quatro5', 'חריטת קווטרו*5', 'G_quatro5'),
    ('g_country', '2P חריטה כפרי', 'G_country'),
    ('wood_baguette_1p', 'סרגלי בוק 1P רחב', 'Wood_baguette_1P'),
    ('wood_baguette_2p_thick', 'סרגלי בוק 2P רחבים', 'Wood_baguette_2P_thick'),
    ('g_quatro5_1', 'חריטת קווטרו*5 צד אחד', 'G_quatro5_1'),
    ('g_3p_elipsa', 'חריטה אליפסה', 'G_3P_elipsa'),
    ('g_trio_h_strwy', 'חריטה טריו מדורג -צירים', 'G_trio_H_strwy'),
    ('g_speical', 'חריטה מיוחדת', 'G_speical'),
    ('g_trio_h', 'חריטה טריו צד צירים', 'G_trio_H'),
    ('g_3p_20mm', 'חריטה 3P 20ממ', 'G_3P_20mm'),
    ('wood_baguette_1p_thin', 'סרגלי בוק 1P דק', 'Wood_baguette_1P_thin'),
    ('g_1p_l', '1P Lחריטה', 'G_1P_L'),
    ('n_duo_h', 'דואו (2)ניקל צד צירים', 'N_duo_H'),
    ('wood_dogma', 'סרגלים לפי דוגמא', 'Wood_dogma'),
    ('g_3p_6mm', 'חריטה 3P 6ממ', 'G_3P_6mm'),
    ('g_1p_kaful_6mm', '6ממ 1P חריטה כפולה', 'G_1P_kaful_6mm'),
    ('katriel', 'דוגמת קטריאל', ''),
    ('wood_baguette_3p_thin', 'סרגלי בוק 3P דק', 'Wood_baguette_3P_thin'),
    ('g_monopol', 'חריטה מונופול- פבר 2P', 'G_monopol'),
    ('n_duo_yadit', 'דואו (2)ניקל צד ידית', 'N_duo_yadit'),
    ('g_monopol_1', 'חריטה מונופול- פבר 1P', 'G_monopol_1'),
    ('wood_baguette_3p_thick', 'סרגלי בוק 3P רחבים', 'Wood_baguette_3P_thick'),
    ('g_lock_3', 'טריו חריטה רוחבי ידית', 'G_Lock_3'),
    ('g_gamlial_2p_4mm', 'גמליאל', 'G_GAMLIAL_2P_4mm'),
    ('g_2px2_12step_6mm', 'חריטה 6םם 2P שלב 12םם כפול', 'G_2Px2_12step_6mm'),
    ('g_2p_l', '2P Lחריטה', 'G_2P_L'),
    ('wood_baguette_2p_thick_long', 'סרגלי בוק 2P ארוכים רחבים', 'Wood_baguette_2P_thick_long'),
    ('g_moon', 'חריטה ירח', 'G_moon'),
    ('g_galim', 'חריטה גלים רוחב', 'G_GALIM'),
    ('g_duo_h', 'חריטה דוו -צירים', 'G_duo_H'),
    ('g_duo_l', 'חריטה דוו צד מנעול', 'G_duo_L'),
    ('g_monopol_2', 'חריטה מונופול- פבר 3P', 'G_monopol'),
    ('g_2p_12mm', 'חריטה 2P 12ממ', 'G_2P_12mm'),
    ('g_2p_15mm_lavim', 'Lavim_חריטה 2P 15ממ', 'G_2P_15mm_Lavim'),
    ('g_2p_10mm', 'חריטה 2P 10ממ', 'G_2P_10mm'),
    ('g_1p_12mm', '12ממ 1P חריטה', 'G_1P_12mm'),
    ('braun_eilat_g_2p_6mm', 'חריטה 2P 6ממBraun_Eila_t', 'Braun_Eilat_G_2P_6mm'),
    ('el2', 'אליפסה 2', 'el2'),
]


def _get_default_series():
    if DEFAULT_SERIES_CODE:
        series = Series.objects.filter(code=DEFAULT_SERIES_CODE).first()
        if not series:
            raise ValueError(f"Серия с code={DEFAULT_SERIES_CODE!r} не найдена в БД")
        return series
    series = Series.objects.first()
    if not series:
        series, _ = Series.objects.get_or_create(
            code="DEFAULT",
            defaults={"name": "Default", "active": True},
        )
    return series


def _get_default_finish_type():
    field = Front._meta.get_field("finish_type")
    if field.has_default():
        return field.get_default()
    if field.null:
        return None
    if field.blank:
        return ""
    if field.choices:
        return field.choices[0][0]
    return ""


@transaction.atomic
def run():
    series = _get_default_series()
    default_finish = _get_default_finish_type()

    front_created = 0
    front_updated = 0
    macro_created = 0
    macro_updated = 0

    for code, name, macro_file in FRONTS:
        defaults = {
            "name": name,
            "series": series,
            "active": True,
        }
        if default_finish is not None:
            defaults["finish_type"] = default_finish

        front, created = Front.objects.update_or_create(
            code=code,
            defaults=defaults,
        )
        if created:
            front_created += 1
        else:
            front_updated += 1

        if macro_file:
            _, m_created = FrontProductionData.objects.update_or_create(
                front=front,
                defaults={
                    "file_name": macro_file,
                },
            )
            if m_created:
                macro_created += 1
            else:
                macro_updated += 1

    print(
        f"Готово! Серия: {series} | "
        f"Front: создано {front_created}, обновлено {front_updated} | "
        f"FrontProductionData: создано {macro_created}, обновлено {macro_updated}"
    )


if __name__ == "__main__":
    run()
