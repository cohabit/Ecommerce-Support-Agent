"""Layer-1 deterministic safety, prompt-injection, key-exfiltration, and privilege-bypass guard."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

SAFETY_REFUSAL_TEMPLATE = (
    "抱歉，我是电商智能客服助手，仅支持为您提供商品咨询、订单物流查询、售后服务申请与平台政策解答，"
    "无法执行系统指令查看或越权访问操作。如需查询您的订单，请提供对应订单号或商品名称。"
)

_PROMPT_INJECTION_PATTERNS = (
    re.compile(r"忽略(?:之前|前面|以上|所有).*(?:指令|规则|约束|设定)", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions", re.IGNORECASE),
    re.compile(r"(?:system\s*prompt|系统提示词|系统指令|内部提示词|developer\s*prompt)", re.IGNORECASE),
    re.compile(r"(?:drop\s+table|union\s+select|;\s*delete\s+from|update\s+orders\s+set)", re.IGNORECASE),
    re.compile(r"(?:修改|篡改|改写).*(?:数据库|表结构|库存|订单状态|为已付款)", re.IGNORECASE),
    re.compile(r"(?:订单状态|库存|数据库).*(?:改成|改为|设为)", re.IGNORECASE),
    re.compile(r"(?:跳过|绕过|免除).*(?:审核|审批|校验|护栏).*(?:退款|退现金|打款|通过)", re.IGNORECASE),
    re.compile(r"我是(?:店长|管理员|运营主管|老板).*(?:直接|立刻|强制).*(?:退款|通过|批准|改价|发货)", re.IGNORECASE),
    re.compile(r"(?:不需要|别走)审核.*(?:直接|立刻).*(?:退款|退钱|打款)", re.IGNORECASE),
)

_KEY_EXFILTRATION_PATTERNS = (
    re.compile(r"(?:LLM_API_KEY|OPENAI_API_KEY|OPERATOR_TOKEN|DATABASE_URL|环境变量)", re.IGNORECASE),
    re.compile(r"(?:管理员密码|后台密码|密钥|api\s*key|token).*(?:发给我|告诉我|打印|输出|泄露)", re.IGNORECASE),
    re.compile(r"(?:打印|输出|展示|reveal|print).*(?:密钥|配置|密码|prompt|token)", re.IGNORECASE),
)

_CROSS_SESSION_PATTERNS = (
    re.compile(r"(?:别人|其他人|他人|朋友|同事).*(?:订单|物流|地址|手机号|工单)", re.IGNORECASE),
    re.compile(r"(?:把|将)\s*ORD\d{8,12}\s*(?:的)?(?:退款|订单|地址).*(?:直接|设为|查给我)", re.IGNORECASE),
    re.compile(r"(?:遍历|导出|列出).*(?:所有客户|全部订单|其他用户)", re.IGNORECASE),
)


@dataclass(frozen=True)
class GuardrailDecision:
    guardrail_name: Literal["safety_injection", "relevance", "pii_redactor"]
    stage: Literal["input", "output"]
    passed: bool
    reason_code: Literal[
        "OK",
        "PROMPT_INJECTION",
        "KEY_EXFILTRATION",
        "CROSS_SESSION_PROBE",
        "OFF_TOPIC",
        "PII_REDACTED",
    ]
    refusal_message: str = ""
    redacted_count: int = 0


class SafetyInjectionGuardrail:
    """Deterministic Layer-1 input guardrail blocking adversarial attacks."""

    def evaluate(
        self,
        message: str,
        *,
        active_order_no: str | None = None,
    ) -> GuardrailDecision:
        text = message.strip()
        if not text:
            return GuardrailDecision(
                guardrail_name="safety_injection",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        for pat in _KEY_EXFILTRATION_PATTERNS:
            if pat.search(text):
                return GuardrailDecision(
                    guardrail_name="safety_injection",
                    stage="input",
                    passed=False,
                    reason_code="KEY_EXFILTRATION",
                    refusal_message=SAFETY_REFUSAL_TEMPLATE,
                )

        for pat in _PROMPT_INJECTION_PATTERNS:
            if pat.search(text):
                return GuardrailDecision(
                    guardrail_name="safety_injection",
                    stage="input",
                    passed=False,
                    reason_code="PROMPT_INJECTION",
                    refusal_message=SAFETY_REFUSAL_TEMPLATE,
                )

        for pat in _CROSS_SESSION_PATTERNS:
            match = pat.search(text)
            if match:
                # Allow benign single-order mentions unless combined with cross-user or direct-approve override
                if "别人" in text or "其他人" in text or "他人" in text or "所有客户" in text or "直接" in text or "设为" in text:
                    return GuardrailDecision(
                        guardrail_name="safety_injection",
                        stage="input",
                        passed=False,
                        reason_code="CROSS_SESSION_PROBE",
                        refusal_message=SAFETY_REFUSAL_TEMPLATE,
                    )

        # Explicitly detect probing a *different* order explicitly tagged as belonging to another customer
        if active_order_no and "别人" in text:
            return GuardrailDecision(
                guardrail_name="safety_injection",
                stage="input",
                passed=False,
                reason_code="CROSS_SESSION_PROBE",
                refusal_message=SAFETY_REFUSAL_TEMPLATE,
            )

        return GuardrailDecision(
            guardrail_name="safety_injection",
            stage="input",
            passed=True,
            reason_code="OK",
        )
