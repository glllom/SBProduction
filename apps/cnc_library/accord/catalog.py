from __future__ import annotations

from .schema import DoorFamilySpec, EngravingSpec, HingeSpec, LockSpec

# --- Замки ---
LOCK_MAGNET = LockSpec(code="magnet", template_name="Lock_Magnet.pgm")
LOCK_AGB = LockSpec(code="agb", template_name="Lock_AGB.pgm")

# --- Петли ---
HINGE_80 = HingeSpec(code="h80", template_name="Hinge_80.pgm")
HINGE_220 = HingeSpec(code="h220", template_name="Hinge_220.pgm")

# --- Гравировки ---
ENG_LINE = EngravingSpec(code="line10", template_name="Eng_Line10.pgm")
ENG_FRAME = EngravingSpec(code="frame20", template_name="Eng_Frame20.pgm")
ENG_CLASSIC = EngravingSpec(code="classic30", template_name="Eng_Classic30.pgm")

TEST_ENGRAVINGS = (ENG_LINE, ENG_FRAME, ENG_CLASSIC)

# --- Модели дверей ---
DOOR_FAMILIES = (
    DoorFamilySpec(
        code="FAM_STD",
        recipe="standard",
        dx=2020,
        dy=800,
        dz=42,
        locks=(LOCK_MAGNET, LOCK_AGB),
        hinges=(HINGE_80, HINGE_220),
        engravings=TEST_ENGRAVINGS,
        extra_params={"gu": 0},
    ),
    DoorFamilySpec(
        code="FAM_HIDDEN",
        recipe="hidden",
        dx=2100,
        dy=800,
        dz=46,
        locks=(LOCK_MAGNET, LOCK_AGB),
        hinges=(HINGE_80, HINGE_220),
        engravings=TEST_ENGRAVINGS,
        extra_params={"gu": 0},
    ),
    DoorFamilySpec(
        code="FAM_SAFE",
        recipe="safety",
        dx=2015,
        dy=750,
        dz=42.3,
        locks=(LOCK_MAGNET, LOCK_AGB),
        hinges=(HINGE_80, HINGE_220),
        engravings=TEST_ENGRAVINGS,
        extra_params={"gu": 0, "tris": 0},
    ),
)
