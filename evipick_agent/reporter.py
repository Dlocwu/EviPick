from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from .evidence import EvidenceStore
from .models import Answer, Goal, Intent, TimingScore
from .verifier import TIMING_LABELS


class DeterministicReporter:
    """用于模型服务失败或校验拒绝场景的安全降级渲染器。

    正常成功流程使用 LLMAnswerReporter。此渲染器刻意保持确定性，确保模型服务
    不可用或生成不安全回答时，系统仍能返回可追溯证据。
    """

    def create(self, goal: Goal, evidence: EvidenceStore) -> Answer:
        if goal.intent == Intent.OPEN_ENDED:
            product = goal.category or goal.keyword
            if product:
                questions = []
                raw_text = str(goal.raw_text)
                budget_unbounded = any(
                    phrase in raw_text
                    for phrase in ("预算不限", "不限预算", "价格不限", "无上限预算", "不设预算")
                )
                if goal.budget_max_cents is None and not budget_unbounded:
                    questions.append("预算大概是多少？")
                if not goal.features:
                    questions.append("主要使用或购买场景是什么？")
                questions.append("在意哪些系列、型号、规格或容量？")
                return Answer(
                    "你想买%s。%s信息补充后我再查询当前商品源。"
                    % (product, "".join(questions))
                )
            return Answer("请告诉我想买的品类、预算和使用场景，我会帮你比较商品和购买时机。")

        if goal.intent == Intent.PRICE_MONITOR_SET and goal.target_price_cents is None:
            return Answer("请告诉我希望降到多少元，我再创建降价监控任务。")

        if goal.intent == Intent.BUDGET_ALLOCATE:
            return Answer("已识别为跨品类预算分配请求。该能力属于 P1，本版先完成 P0 选品与时机判断。")

        search = evidence.result_data("search")
        prices = evidence.result_data("prices").get("prices", {})
        items = list(search.get("items", []))
        if not items:
            if evidence.result_data("xhs_models"):
                return self._xhs_recommend(goal, evidence, items, prices)
            if search.get("relevance_filter", {}).get("removed", 0):
                return Answer("本次搜索结果中的商品与%s需求不匹配，已排除无关商品，暂时没有可推荐的候选。你可以补充品牌或型号后再试。" % (goal.category or goal.keyword or "当前"))
            return Answer("暂时没有找到满足条件的商品。你可以放宽预算或补充品类信息后再试。")

        if goal.intent == Intent.TIMING_ADVICE:
            return self._timing(
                items[0], prices, evidence.result_data("timing"), search
            )
        if goal.intent == Intent.PRICE_COMPARE:
            return self._price_compare(items[0], prices, search)
        if goal.intent == Intent.PRODUCT_RECOMMEND:
            if evidence.result_data("xhs_models"):
                return self._xhs_recommend(goal, evidence, items, prices)
            return self._recommend(goal, items, prices, search)
        if goal.intent == Intent.PRICE_MONITOR_SET:
            return self._monitor(evidence.result_data("monitor"))
        return Answer("当前请求暂不在 P0 支持范围内。")

    def conversation_fallback(self, raw_text: str) -> Answer:
        return Answer(
            "LLM 暂时无法生成这轮回复。请稍后重试，或直接描述你希望我帮助解决的问题。"
        )

    def clarification(self, goal: Goal, kind: str) -> Answer:
        product = goal.category or goal.keyword or "这个品类"
        if kind == "shopping_budget_required":
            return Answer(
                "你想买%s，预算大概是多少？如果预算不设上限，也可以直接说“预算不限”。"
                % product
            )
        if kind == "shopping_preference_required":
            return Answer(
                "你购买%s时最在意什么规格或使用场景？" % product
            )
        if kind == "shopping_profile_and_xhs_consent":
            return Answer(
                "你想买%s。主要是办公、游戏、设计剪辑还是便携使用？"
                "如果你还没想好，我也可以先搜索小红书公开笔记，统计有来源链接的 Top3 具体型号，再去当前商品源逐款查价格。需要我这样查吗？"
                % product
            )
        if kind == "xhs_consent_required":
            return Answer(
                "没关系。需要我先搜索小红书公开笔记，统计带原帖链接的 Top3 具体型号，"
                "再去当前商品源逐款查询价格吗？你也可以说“不用，直接查商品源”。"
            )
        return self.create(goal, EvidenceStore())

    def xhs_failure(self, errors: Dict[str, str]) -> Answer:
        message = " ".join(errors.values())
        if "NOT_LOGGED_IN" in message:
            reason = "小红书 MCP 当前未登录，请先在本地服务中完成扫码登录"
        elif "UNAVAILABLE" in message:
            reason = "本地小红书 MCP 服务当前不可用，请确认服务已在 127.0.0.1:18060 启动"
        else:
            reason = "小红书公开笔记查询失败"
        return Answer(
            "%s。本次没有生成无来源的型号推荐。你可以修复后重试，或回复“不用小红书，直接查商品源”进行降级查询。"
            % reason
        )

    def xhs_preview(self, models: List[Dict[str, Any]], ask_commerce: bool = True) -> Answer:
        label = _feedback_source_label(models)
        if not models:
            return Answer(
                "已完成%s检索，但没有提取到同时具备具体型号和原帖链接的候选。"
                "本次不会补造型号；你可以补充使用场景，或让我直接按品类查询当前商品源。"
                % label
            )
        lines = ["%s中提及较多、且有原帖可核验的 Top%d 型号：" % (label, len(models))]
        for index, model in enumerate(models[:3], 1):
            name = str(model.get("model") or "未知型号")
            lines.extend([
                "",
                "%d. %s｜样本中 %s/%s 篇笔记提及"
                % (index, name, model.get("mention_count", 0), model.get("total_notes", 0)),
            ])
            if model.get("fit_reason"):
                lines.append("   适配理由：%s" % model["fit_reason"])
            pros = [item for item in model.get("pros", []) if isinstance(item, str)]
            cons = [item for item in model.get("cons", []) if isinstance(item, str)]
            if pros:
                lines.append("   笔记中提到的优点：%s" % "；".join(pros[:3]))
            if cons:
                lines.append("   需要留意：%s" % "；".join(cons[:3]))
            evidence_posts = [
                post for post in model.get("evidence_posts", []) if isinstance(post, dict)
            ]
            if evidence_posts:
                for post in evidence_posts[:2]:
                    if post.get("url"):
                        lines.append("   - %s：%s" % (post.get("title") or "代表笔记", post["url"]))
            else:
                for url in model.get("evidence_urls", [])[:2]:
                    if isinstance(url, str):
                        lines.append("   - 代表笔记：%s" % url)
        captured = next(
            (str(model.get("captured_at")) for model in models if model.get("captured_at")),
            "",
        )
        lines.extend([
            "",
            "采集时间：%s。" % captured if captured else "采集时间以笔记查询结果为准。",
            "说明：提及次数只代表本次公开样本，不等于销量、品质或全站排名。",
        ])
        if any(model.get("analysis_source") == "llm" for model in models):
            lines.append(
                "排序方式：LLM 根据你的需求分析候选笔记；型号与结论均保留原帖引用，并经过候选及引用校验。"
            )
        if ask_commerce:
            lines.append("\n要继续拿这 3 个型号去当前商品源查询报价吗？确认后我才会调用商品源。")
        else:
            lines.append("\n好的，本轮停在%s证据，不调用商品源。" % label)
        return Answer("\n".join(lines))

    def raw_fallback(self, evidence: EvidenceStore) -> Answer:
        prices = evidence.result_data("prices").get("prices", {})
        if not prices:
            return Answer("数据查询未完成，请稍后重试。")
        lines = ["数据已查询完成；生成结论未通过校验，以下仅展示可溯源原始价格："]
        for sku_id, info in list(prices.items())[:3]:
            lines.append("- %s：当前 %s，%s" % (
                sku_id,
                _money(info.get("current_price_cents"), info.get("currency")),
                _history_text(info),
            ))
        return Answer("\n".join(lines))

    def execution_failure(self, errors: Dict[str, str], data_source: str) -> Answer:
        if "monitor" in errors:
            return Answer("商品价格已查询，但降价监控任务保存失败。本次没有创建监控，请稍后重试。")
        message = " ".join(errors.values())
        if "ANT_PLANET_EMPTY_RESULT" in message:
            return Answer(
                "蚂蚁星球本次没有返回匹配商品，且未获授权打开京东浏览器，因此没有生成推荐。"
            )
        if "ANT_PLANET_" in message:
            return Answer(
                "蚂蚁星球商品接口本次不可用，且未执行京东浏览器查询，因此没有生成推荐。"
            )
        if data_source in {
            "jd_browser_playwright",
            "jd_union_api_with_browser_fallback",
            "jd_search_page_with_union_auxiliary",
            "ant_planet_with_jd_browser_fallback",
            "ant_planet_with_union_auxiliary_and_jd_browser_fallback",
        }:
            if "CLI_NOT_INSTALLED" in message:
                return Answer("Playwright CLI 尚未安装。请先运行 npm install，再重新查询。")
            if "JD_LOGIN_REQUIRED" in message:
                return Answer("京东后台浏览器的登录态已失效或尚未建立。请运行 python3 -m evipick_agent.jd_login 扫码登录一次，之后查询将在后台无感进行。")
            if "BROWSER_SESSION_LOST" in message:
                return Answer("京东后台浏览器连接已断开。请重试；若登录态失效，运行 python3 -m evipick_agent.jd_login 重新登录。")
            if "JD_RESPONSE_TIMEOUT" in message or "BROWSER_TIMEOUT" in message:
                return Answer("京东后台页面本次没有在限定时间内返回商品数据。请稍后重试；若登录态失效，运行 python3 -m evipick_agent.jd_login。")
            if "JD_RATE_LIMITED" in message:
                return Answer("京东当前提示访问频繁。本次没有可靠商品数据，请稍后再查询。")
            return Answer("京东后台浏览器查询失败。本次没有生成商品结论，请检查登录态后重试。")
        return Answer("商品数据查询失败，本次没有生成推荐结论。请稍后重试。")

    def _monitor(self, monitor: Dict[str, Any]) -> Answer:
        if not monitor:
            return Answer("商品已找到，但降价监控任务没有创建成功。")
        reached = monitor.get("status") == "triggered"
        state = "当前价格已经达到目标价" if reached else "任务已启用"
        lines = [
            "降价监控已创建：%s" % monitor.get("title", monitor.get("sku_id", "商品")),
            "当前价格 %s，目标价格 %s，%s。"
            % (
                _money(monitor.get("current_price_cents"), monitor.get("currency")),
                _money(monitor.get("target_price_cents"), monitor.get("currency")),
                state,
            ),
            "任务编号：%s" % monitor.get("monitor_id", ""),
        ]
        if monitor.get("material_url"):
            lines.append("商品链接：%s" % monitor["material_url"])
        return Answer("\n".join(lines))

    def _recommend(
        self,
        goal: Goal,
        items: List[Dict[str, Any]],
        prices: Dict[str, Dict[str, Any]],
        search: Dict[str, Any],
    ) -> Answer:
        def score(item: Dict[str, Any]) -> float:
            feature_hits = len(set(goal.features) & set(item.get("features", [])))
            price = prices.get(item["sku_id"], {})
            percentile = price.get("price_percentile")
            price_value = 1.0 - float(percentile) if isinstance(percentile, (int, float)) else 0.5
            trust = 0.25 if item.get("is_self_operated") else 0.0
            return (
                feature_hits * 2.0
                + float(item.get("comment_score", 0))
                + price_value
                + trust
                + _comment_signal(item.get("comment_count"))
            )

        ranked = sorted(items, key=score, reverse=True)[:3]
        lines = ["更匹配你需求的 %d 款是：" % len(ranked)]
        for index, item in enumerate(ranked, 1):
            price = prices.get(item["sku_id"], {})
            features = [feature for feature in goal.features if feature in item.get("features", [])]
            match_text = "、".join(features) if features else "品类和预算"
            history = _history_text(price)
            position = "，当前接近历史低价" if price.get("is_near_lowest") else ""
            lines.extend([
                "",
                "%d. %s｜%s" % (index, item["title"], _money(price.get("current_price_cents"), price.get("currency") or item.get("currency"))),
                "%s%s。匹配项：%s。" % (history, position, match_text),
            ])
            details = _commerce_details(item, price)
            if details:
                lines.append(details)
            if item.get("material_url"):
                lines.append("商品链接：%s" % item["material_url"])
        source = search.get("source")
        if source == "mock_jd":
            source_text = "价格来自当前开发用 Mock 京东适配器。"
        elif source in {"jd_union_jingfen_fallback", "jd_union_authorized_catalog"}:
            source_text = "价格来自京东联盟实时接口；候选商品来自已授权的热销榜和京粉精选池，并在本地按需求筛选。"
        elif source in {"jd_browser_playwright", "jd_browser_playwright_fallback", "jd_browser_search_page"}:
            source_text = (
                "当前价格来自 EviPick 独立的京东后台浏览器，以搜索结果页的页面展示价为准，"
                "不代表商品详情页或最终结算价；"
                "历史价格由相同口径的本地查询快照逐步积累，样本不足时会明确标注。"
            )
        elif source == "ant_planet_jd_public":
            source_text = (
                "当前价格来自蚂蚁星球（好京客）聚合的京东商品数据，未使用你的京东登录态；"
                "属于第三方参考价，不代表京东搜索页、账号个性化价格或最终结算价。"
            )
        elif source == "ebay_browse_api":
            source_text = (
                "价格来自 eBay Browse API 的当前刊登价，币种以结果标注为准；"
                "可能不含运费、税费和结算时的其他调整。"
            )
        else:
            source_text = "价格来自当前配置的商品数据适配器。"
        context = _observation_context(search)
        lines.extend(["", source_text + (" " + context if context else "")])
        return Answer("\n".join(lines))

    def _xhs_recommend(
        self,
        goal: Goal,
        evidence: EvidenceStore,
        items: List[Dict[str, Any]],
        prices: Dict[str, Dict[str, Any]],
    ) -> Answer:
        models = evidence.result_data("xhs_models").get("models", [])
        item_by_model = {
            str(item.get("xhs_model", "")): item for item in items if item.get("xhs_model")
        }
        label = _feedback_source_label(models)
        if not models:
            return Answer(
                "已查询%s，但没有提取到同时具备具体型号和原帖链接的候选。"
                "本次不会补造型号；你可以补充用途，或回复“不用查口碑，直接查商品源”。"
                % label
            )
        lines = ["根据本次%s样本，提及较多且有原帖可核验的 Top%d 型号：" % (label, len(models))]
        for index, model in enumerate(models, 1):
            name = str(model.get("model", "未知型号"))
            count = model.get("mention_count", 0)
            total = model.get("total_notes", 0)
            lines.extend(["", "%d. %s｜样本中 %s/%s 篇笔记提及" % (index, name, count, total)])
            urls = [url for url in model.get("evidence_urls", []) if isinstance(url, str)]
            if urls:
                lines.append("代表笔记：%s" % urls[0])
            item = item_by_model.get(name)
            if item:
                price = prices.get(str(item.get("sku_id")), {})
                lines.append("商品匹配：%s｜%s" % (item.get("title", name), _money(price.get("current_price_cents"), price.get("currency") or item.get("currency"))))
                history = _history_text(price)
                lines.append("价格依据：%s。" % history)
                if item.get("material_url"):
                    lines.append("京东链接：%s" % item["material_url"])
            else:
                lines.append("京东匹配：暂未找到符合当前预算的可靠商品结果。")
        captured = next((str(model.get("captured_at")) for model in models if model.get("captured_at")), "")
        lines.extend([
            "",
            "采集时间：%s。" % captured if captured else "采集时间以各笔记查询结果为准。",
            "说明：提及次数只反映本次公开笔记样本，不等于销量、质量结论或全站热度；请结合京东商品页参数复核。",
        ])
        search = evidence.result_data("search")
        if search.get("source") == "ant_planet_jd_public":
            lines.append(
                "价格来源：蚂蚁星球（好京客）聚合的京东商品数据，未使用你的京东登录态；"
                "属于第三方参考价，不代表京东搜索页或最终结算价。"
            )
        return Answer("\n".join(lines))

    def _price_compare(
        self,
        item: Dict[str, Any],
        prices: Dict[str, Dict[str, Any]],
        search: Dict[str, Any],
    ) -> Answer:
        price = prices.get(item["sku_id"], {})
        percentile = price.get("price_percentile")
        history = _history_text(price)
        position = (
            "当前处于历史 %d%% 分位" % int(round(float(percentile) * 100))
            if isinstance(percentile, (int, float))
            else "暂无完整历史价格分位数据"
        )
        lines = [
            "%s 当前价格为 %s，%s；%s。"
            % (item["title"], _money(price.get("current_price_cents"), price.get("currency") or item.get("currency")), history, position)
        ]
        details = _commerce_details(item, price)
        if details:
            lines.append(details)
        if item.get("material_url"):
            lines.append("商品链接：%s" % item["material_url"])
        context = _observation_context(search)
        if context:
            lines.append(context)
        return Answer("\n".join(lines))

    def _timing(
        self,
        item: Dict[str, Any],
        prices: Dict[str, Dict[str, Any]],
        timing: Dict[str, Any],
        search: Optional[Dict[str, Any]] = None,
    ) -> Answer:
        if not timing or "timing_score" not in timing:
            price = prices.get(item["sku_id"], {})
            if "history_sample_count" in price:
                history_note = "价格历史不足 30 个连续性合格的自然日"
            else:
                history_note = "缺少完整的 180 天价格序列"
            text = (
                "%s 当前价格为 %s。实时价格已获取，但%s，"
                "暂时无法可靠判断现在买还是等待。"
                % (item["title"], _money(price.get("current_price_cents"), price.get("currency") or item.get("currency")), history_note)
            )
            context = _observation_context(search or {})
            return Answer(text + (("\n" + context) if context else ""))
        score = TimingScore(timing["timing_score"])
        price = prices.get(item["sku_id"], {})
        promotion = timing["next_promotion"]
        distinct_days = timing.get("history_distinct_days")
        history_scope = (
            "基于本地 %d 个自然日价格样本" % distinct_days
            if isinstance(distinct_days, int) and distinct_days > 0
            else "处于近 180 天历史"
        )
        text = (
            "时机建议：%s\n"
            "%s 当前价格为 %s，%s %d%% 分位。\n"
            "距%s还有 %d 天，该品类历史平均折扣约 %d%%。%s"
            % (
                TIMING_LABELS[score],
                item["title"],
                _money(price.get("current_price_cents"), price.get("currency") or item.get("currency")),
                history_scope,
                int(round(float(timing["price_position"]) * 100)),
                promotion["name"],
                promotion["days_until"],
                int(round(float(timing["category_avg_discount"]) * 100)),
                timing["reasoning"],
            )
        )
        context = _observation_context(search or {})
        if context:
            text += "\n" + context
        return Answer(text, timing_conclusion=score)


def _yuan(cents: Any) -> str:
    if not isinstance(cents, int):
        return "暂无数据"
    return "¥%.2f" % (cents / 100)


def _money(cents: Any, currency: Any = None) -> str:
    if not isinstance(cents, int):
        return "暂无数据"
    code = str(currency or "CNY").upper()
    symbols = {"CNY": "¥", "USD": "$", "EUR": "€", "GBP": "£", "HKD": "HK$", "AUD": "A$", "CAD": "C$", "SGD": "S$"}
    symbol = symbols.get(code)
    return "%s%.2f" % (symbol, cents / 100) if symbol else "%s %.2f" % (code, cents / 100)


def _history_text(price: Dict[str, Any]) -> str:
    low = price.get("lowest_price_cents")
    if low is None:
        samples = price.get("history_sample_count")
        if isinstance(samples, int) and samples > 0:
            return "本地历史样本不足（已记录 %d 次）" % samples
        return "暂无历史数据"
    days = price.get("history_days")
    if isinstance(days, int) and days > 0:
        prefix = "近 %d 天最低 " % days
    else:
        prefix = "联盟接口返回最低 "
    return prefix + _money(low, price.get("currency"))


def _commerce_details(item: Dict[str, Any], price: Dict[str, Any]) -> str:
    parts = []
    original = price.get("original_price_cents") or item.get("original_price_cents")
    current = price.get("current_price_cents")
    if isinstance(original, int) and isinstance(current, int) and original > current:
        discount = int(round((1 - current / original) * 100))
        parts.append("页面原价 %s，约优惠 %d%%" % (_money(original, price.get("currency") or item.get("currency")), discount))
    shop = item.get("shop_name")
    if shop:
        parts.append("店铺：%s" % shop)
    if item.get("is_self_operated"):
        parts.append("京东自营")
    comments = item.get("comment_count")
    if comments not in {None, ""}:
        parts.append("评价：%s" % comments)
    if item.get("stock_available") is False or item.get("deliveryable") is False:
        parts.append("当前页面显示不可配送或缺货")
    return "；".join(parts) + ("。" if parts else "")


def _feedback_source_label(models: List[Dict[str, Any]]) -> str:
    urls: List[str] = []
    for model in models:
        if not isinstance(model, dict):
            continue
        for url in model.get("evidence_urls", []) or []:
            if isinstance(url, str):
                urls.append(url)
        for post in model.get("evidence_posts", []) or []:
            if isinstance(post, dict) and isinstance(post.get("url"), str):
                urls.append(post["url"])
    joined = " ".join(urls).lower()
    if "zol.com.cn" in joined:
        return "ZOL 中关村在线用户点评"
    if "zhihu.com" in joined:
        return "知乎问答"
    if "xiaohongshu.com" in joined:
        return "小红书公开笔记"
    if "bing.com" in joined:
        return "公开网络评测"
    return "公开口碑"


def _comment_signal(value: Any) -> float:
    if isinstance(value, (int, float)):
        count = float(value)
    else:
        text = str(value or "").replace(",", "").strip().lower()
        match = re.search(r"([0-9]+(?:\.[0-9]+)?)", text)
        if not match:
            return 0.0
        count = float(match.group(1))
        if "万" in text:
            count *= 10000
        elif "k" in text:
            count *= 1000
    return min(math.log10(max(count, 1)) / 20.0, 0.35)


def _observation_context(search: Dict[str, Any]) -> str:
    parts = []
    if search.get("price_source") == "jd_search_page":
        parts.append("价格口径：京东搜索结果页展示价，不代表详情页或最终结算价")
    elif search.get("price_source") == "ant_planet_aggregated_jd":
        parts.append(
            "价格口径：蚂蚁星球（好京客）第三方聚合参考价，未使用京东登录态，"
            "不代表京东搜索页、账号个性化价格或最终结算价"
        )
    elif search.get("price_source") == "ebay_browse_api":
        parts.append("价格口径：eBay 当前刊登价，可能不含运费、税费和结算调整")
        if search.get("marketplace_id"):
            parts.append("市场：%s" % search["marketplace_id"])
    observed = search.get("observed_at")
    if isinstance(observed, str) and observed:
        try:
            parsed = datetime.fromisoformat(observed.replace("Z", "+00:00")).astimezone()
            parts.append("采集时间：%s" % parsed.strftime("%Y-%m-%d %H:%M"))
        except ValueError:
            pass
    region = search.get("delivery_region")
    if isinstance(region, str) and region.strip():
        parts.append("页面配送地区：%s" % region.strip())
    return "；".join(parts) + ("。" if parts else "")
