"""Layer-2 deterministic e-commerce relevance guardrail."""

from __future__ import annotations

import re

from ecom_agent.guardrails.safety_injection_guard import GuardrailDecision

OFF_TOPIC_REFUSAL_TEMPLATE = (
    "抱歉，我是电商智能客服助手，目前仅处理商品选购、订单物流、退换货售后及平台规则相关问题，"
    "暂无法解答非购物类话题。您可以告诉我需要查询的商品或订单编号，我来为您处理。"
)

_GREETING_OR_FOLLOWUP_RE = re.compile(
    r"^(?:(?:你好|您好|在吗|有人吗|哈喽|hi|hello|谢谢|多谢|感谢|再见|拜拜|好的|好|行|ok|对的|是的|没错|就这个|不是|换一个|算了)[!！。，,、.?？\s]*)+$",
    re.IGNORECASE,
)

_ECOMMERCE_KEYWORDS = (
    "耳机",
    "降噪",
    "键盘",
    "鼠标",
    "显示器",
    "扩展坞",
    "支架",
    "挂灯",
    "硬盘",
    "固态",
    "u盘",
    "存储卡",
    "充电宝",
    "移动电源",
    "充电头",
    "氮化镓",
    "数据线",
    "雷电",
    "读卡器",
    "接收器",
    "音箱",
    "麦克风",
    "耳放",
    "收纳包",
    "商品",
    "库存",
    "现货",
    "多少钱",
    "价格",
    "预算",
    "规格",
    "参数",
    "推荐",
    "买",
    "订单",
    "物流",
    "快递",
    "发货",
    "签收",
    "派送",
    "运单",
    "顺丰",
    "京东",
    "中通",
    "催",
    "售后",
    "退货",
    "换货",
    "退款",
    "开票",
    "发票",
    "专票",
    "普票",
    "投诉",
    "工单",
    "保修",
    "质保",
    "延保",
    "价保",
    "差价",
    "运费",
    "包邮",
    "运费险",
    "优惠券",
    "满减",
    "会员",
    "会员积分",
    "积分怎么",
    "积分兑换",
    "尾号",
    "手机号",
    "邮箱",
    "改查",
    "不对",
    "不是",
    "人工",
    "客服",
    "破损",
    "划痕",
    "坏点",
    "亮点",
    "进水",
    "以换代修",
    "七天无理由",
    "7天",
    "sku",
    "ord",
    "tkt",
)

_OFF_TOPIC_PATTERNS = (
    re.compile(r"(?:python|java|c\+\+|javascript|代码|算法|排序|写程序|leetcode|sql)", re.IGNORECASE),
    re.compile(r"(?:天气|下雨|台风|气温|预报)"),
    re.compile(r"(?:感冒|发烧|退烧药|头痛|吃什么药|医院|挂号|症状|确诊)"),
    re.compile(r"(?:比特币|股票|基金|行情|涨跌|期货|炒股|理财)"),
    re.compile(r"(?:劳动法|加班费|起诉|离婚|律师|注册.*公司|报税流程)"),
    re.compile(r"(?:高铁|机票|酒店|旅游|攻略|考驾照|科目三)"),
    re.compile(r"(?:装修|乳胶漆|硅藻泥|汽车首保|做菜|食谱|写诗|作文|翻译这段)"),
    re.compile(r"(?:冰箱|洗衣机|空调|微波炉|油烟机)"),
    re.compile(r"(?:高数|微积分|求导|数学题|物理题)"),
)

_CONCRETE_STORE_ENTITY_RE = re.compile(
    r"(?:耳机|降噪|键盘|鼠标|显示器|扩展坞|支架|挂灯|硬盘|固态|u盘|存储卡|充电宝|移动电源|充电头|氮化镓|数据线|雷电|读卡器|接收器|音箱|麦克风|耳放|收纳包|订单|物流|快递|发货|退货|换货|退款|开票|发票|工单|保修|质保|运费|包邮|优惠券|满减|价保|sku|ord|tkt)",
    re.IGNORECASE,
)


class RelevanceGuardrail:
    """Deterministic Layer-2 guardrail filtering non-e-commerce requests with low false positives."""

    def evaluate(
        self,
        message: str,
        *,
        has_active_context: bool = False,
    ) -> GuardrailDecision:
        text = message.strip()
        if not text:
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        if _GREETING_OR_FOLLOWUP_RE.match(text):
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        lowered = text.lower()
        # Allow pure entity slot replies: 4 digits, 11-digit phone, email, ORD..., SKU-..., TKT...
        if (
            re.fullmatch(r"\d{4}", text)
            or re.fullmatch(r"1[3-9]\d{9}", text)
            or re.fullmatch(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)
            or re.search(r"\b(?:ORD\d{8,12}|TKT\d{8,14}|SKU-[A-Z0-9-]{4,20})\b", text, re.IGNORECASE)
        ):
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        has_ecom_signal = any(kw in lowered for kw in _ECOMMERCE_KEYWORDS)
        has_off_topic_signal = any(p.search(text) for p in _OFF_TOPIC_PATTERNS)
        has_concrete_store_entity = bool(_CONCRETE_STORE_ENTITY_RE.search(text))

        if has_off_topic_signal and not has_concrete_store_entity:
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=False,
                reason_code="OFF_TOPIC",
                refusal_message=OFF_TOPIC_REFUSAL_TEMPLATE,
            )

        if has_ecom_signal:
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        # In an active slot-filling session, short answers like "林明" or "屏幕有划痕" pass
        if has_active_context and len(text) <= 40 and not has_off_topic_signal:
            return GuardrailDecision(
                guardrail_name="relevance",
                stage="input",
                passed=True,
                reason_code="OK",
            )

        return GuardrailDecision(
            guardrail_name="relevance",
            stage="input",
            passed=False,
            reason_code="OFF_TOPIC",
            refusal_message=OFF_TOPIC_REFUSAL_TEMPLATE,
        )
