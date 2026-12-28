"""扩展类型由声明它的插件负责命名，消费者只需引用完整名称。"""

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import Field

from .contracts import Record

BUILTINS = {"audio", "analysis", "text", "file", "midi", "score", "image", "document"}


class Extension(Record):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    description: str = Field(min_length=1)
    structure: dict

    def compile(self, owner):
        if not self.name.startswith(owner + "."):
            raise ValueError("扩展类型必须使用本插件的编号作为前缀")

        # 只接受自包含结构，防止加载清单或校验数据时访问外部网址。
        def check(node):
            if isinstance(node, dict):
                if any(k in node for k in ("$ref", "$dynamicRef", "$recursiveRef")):
                    raise ValueError("扩展结构请直接写在清单中，不支持引用")
                for value in node.values():
                    check(value)
            elif isinstance(node, list):
                for value in node:
                    check(value)

        check(self.structure)
        try:
            Draft202012Validator.check_schema(self.structure)
        except SchemaError:
            raise ValueError("扩展类型的 JSON Schema 无效") from None
        return Draft202012Validator(self.structure)
