"""原型阶段统一业务异常：明确区分输入错误、不可处理与结构过复杂。"""


class PapercutError(Exception):
    """原型算法错误基类。"""

    def __init__(self, message, reason="papercut_error", code=40001):
        super().__init__(message)
        self.reason = reason
        self.code = code


class ImageInputError(PapercutError):
    """上传参数或图片格式不符合要求。"""

    def __init__(self, message, reason="input_error"):
        super().__init__(message, reason=reason, code=40001)


class ImageDecodeError(ImageInputError):
    """图片损坏、为空或无法解码。"""

    def __init__(self, message="图片已损坏或无法识别"):
        super().__init__(message, reason="decode_error")


class ImageTooLarge(ImageInputError):
    """文件大小、像素总数超限或尺寸过小。"""

    def __init__(self, message="图片大小或像素数量超出限制", reason="size_error"):
        super().__init__(message, reason=reason)


class ImageUnusable(PapercutError):
    """图片可以解码，但无法可靠提取主体（纯色、模糊、对比不足等）。"""

    def __init__(self, message, reason="unusable"):
        super().__init__(message, reason=reason, code=42201)


class MethodMismatch(PapercutError):
    """用户主动选择的剪纸方式与参考图片特征不匹配。"""

    def __init__(self, message):
        super().__init__(message, reason="method_mismatch", code=42202)


class StructureComplex(PapercutError):
    """图案结构过于复杂，当前原型无法保证可剪制性。"""

    def __init__(self, message="当前图案结构较复杂，建议简化后重试"):
        super().__init__(message, reason="structure_complex", code=42203)
