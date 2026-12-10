"""企业合同智能审核系统 —— 多 Agent 参考实现。

模块结构：
    constants      全局枚举与量化标准（AC-1/2/8）
    validation     零依赖 JSON Schema 校验器
    schemas        各 Agent 输出 Schema 与统一 envelope（AC-3/4/5/6）
    legal_basis    法条白名单与幻觉检测支持（AC-6/33）
    json_utils     宽松 JSON 解析（AC-13）
    llm            OpenAI 兼容客户端 + 离线规则引擎（AC-28/32）
    prompts        版本化提示词库（AC-7/26/27/29）
    agents         11 个子 Agent
    quality        确定性质量检查（AC-23）
    orchestrator   总控状态机：并行/重试/超时/降级（AC-9/10/11/12/14）
    cli            命令行入口
"""

__version__ = "1.1.0"
