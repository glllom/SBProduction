from __future__ import annotations

from .schema import DoorFamilySpec, EngravingSpec, HingeSpec, LockSpec

# --- Замки ---
LOCK_MAGNET = LockSpec(code="mag", template_name="Lock_Magnet.pgm")
LOCK_MAGNET_19 = LockSpec(code="mag_19", template_name="Lock_Magnet_19.pgm")
LOCK_ISEO = LockSpec(code="iseo", template_name="Lock_iseo.pgm")
LOCK_ISEO_ROLL_X0 = LockSpec(code="iseo_rol_X0", template_name="Lock_roll_X0.pgm")
LOCK_ISEO_ROLL_XX = LockSpec(code="iseo_rol_XX", template_name="Lock_roll_XX.pgm")
LOCK_AGB = LockSpec(code="agb", template_name="Lock_AGB.pgm")
LOCK_SUN = LockSpec(code="sun", template_name="Lock_sun.pgm")
LOCK_SUN_biter = LockSpec(code="sun_biter", template_name="Lock_sun_biter.pgm")

# --- Петли ---
HINGE_CEMOM = HingeSpec(code="cemom", template_name="Hinge_cemom.pgm")
HINGE_book = HingeSpec(code="book", template_name="Hinge_book.pgm")
HINGE_OTLAV = HingeSpec(code="otlav190", template_name="Hinge_otlav190.pgm")

# --- Гравировки ---
ENG_1P_6MM = EngravingSpec(code="1p_6mm", template_name="1p_6mm.pgm")
ENG_FRAME = EngravingSpec(code="frame20", template_name="Eng_Frame20.pgm")
ENG_CLASSIC = EngravingSpec(code="classic30", template_name="Eng_Classic30.pgm")

# --- Окна ---
LONDON = EngravingSpec(code="london", template_name="london.pgm")

TEST_ENGRAVINGS = (ENG_1P_6MM, ENG_FRAME, ENG_CLASSIC)

# --- Модели дверей ---
DOOR_FAMILIES = (
    DoorFamilySpec(
        code="f09",
        recipe="standard",
        dx=2020,
        dy=800,
        dz=42,
        locks=(LOCK_MAGNET,),
        hinges=(HINGE_CEMOM, HINGE_OTLAV),
        engravings=TEST_ENGRAVINGS,
        extra_params={"guil": 0, "ret": 0},
    ),
    DoorFamilySpec(
        code="f02",
        recipe="hidden",
        dx=2150,
        dy=723,
        dz=60,
        locks=(LOCK_MAGNET, LOCK_ISEO, LOCK_ISEO_ROLL_X0, LOCK_ISEO_ROLL_XX),
        hinges=(HINGE_CEMOM, HINGE_OTLAV),
        engravings=TEST_ENGRAVINGS,
        extra_params={"gu": 0},
    ),
    DoorFamilySpec(
        code="sliding",
        recipe="sliding",
        dx=2020,
        dy=750,
        dz=41.5,
        locks=(LOCK_SUN, LOCK_SUN_biter),
        hinges=(),
        engravings=TEST_ENGRAVINGS,
        extra_params={"integr": 0, },
    ),
)
