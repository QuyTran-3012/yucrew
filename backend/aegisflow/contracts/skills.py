"""Giới hạn skill cho mỗi stage."""

from typing import Literal

MAX_STAGE_SKILLS = 10

Fact = Literal["design_full", "design_large", "data_change", "api_change", "ui_change", "no_design_system"]
