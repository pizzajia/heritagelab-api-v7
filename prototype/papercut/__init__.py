"""S18.1 AI 剪纸工坊隔离算法原型。

本包只用于 S18.1 技术设计与算法可行性验证：
- 不注册 FastAPI 路由；
- 不读写正式数据库；
- 不调用任何真实付费 AI；
- 所有依赖仅使用项目已有的 Pillow 与 Python 标准库。
"""
from .errors import (
    ImageDecodeError,
    ImageInputError,
    ImageTooLarge,
    ImageUnusable,
    MethodMismatch,
    PapercutError,
    StructureComplex,
)
from .pipeline import analyze_and_design, generate_evidence_bundle

__all__ = [
    "ImageDecodeError",
    "ImageInputError",
    "ImageTooLarge",
    "ImageUnusable",
    "MethodMismatch",
    "PapercutError",
    "StructureComplex",
    "analyze_and_design",
    "generate_evidence_bundle",
]
