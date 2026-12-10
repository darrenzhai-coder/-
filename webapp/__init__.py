"""合同智能审核系统 · Web 可视化界面（契约 §10.6）。

- ``webapp.api``    ：与框架无关的纯函数请求处理器 ``handle(...)``
- ``webapp.server`` ：默认 stdlib http.server，``--fastapi`` 切 ASGI 适配层

启动::

    python -m webapp.server --port 8000
"""

from .api import VERSION, handle  # noqa: F401

__version__ = VERSION
__all__ = ["VERSION", "handle", "__version__"]
