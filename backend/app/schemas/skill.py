from __future__ import annotations

from pydantic import BaseModel


class SkillOut(BaseModel):
    name: str
    description: str = ""
    source: str = "project"


class InstructionOut(BaseModel):
    scope: str
    path: str
    text: str
