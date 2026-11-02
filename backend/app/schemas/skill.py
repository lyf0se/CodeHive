from __future__ import annotations

from pydantic import BaseModel, Field


class SkillOut(BaseModel):
    name: str
    description: str = ""
    source: str = "project"


class SkillDetailOut(SkillOut):
    body: str = ""
    allowed_tools: list[str] = Field(default_factory=list)
    context: str = ""
    path: str = ""


class SkillCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    body: str = ""
    allowed_tools: list[str] = Field(default_factory=list)
    context: str = ""
    # 也可以直接粘贴/上传完整的 SKILL.md 内容，优先于上面的字段。
    content: str = ""
    overwrite: bool = False


class SkillUpdate(BaseModel):
    """局部更新：未提供的字段保持原值；`name` 填了就是重命名。"""

    name: str | None = Field(default=None, max_length=64)
    description: str | None = None
    body: str | None = None
    allowed_tools: list[str] | None = None
    context: str | None = None
    content: str = ""


class SkillWriteOut(BaseModel):
    name: str
    path: str


class InstructionOut(BaseModel):
    scope: str
    path: str
    text: str
