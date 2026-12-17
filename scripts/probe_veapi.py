"""维易 3C 数据源字段探活脚本（零依赖，仅标准库）。

用法：
  python scripts/probe_veapi.py --key Vxxxx --keyword "iPhone 15"
"""
import argparse, json
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from pathlib import Path

BASE = "http://api.veapi.cn"
SEARCH = BASE + "/jd/jd_search"
BIGFIELD = BASE + "/jd/bigfield"
OUT = Path(__file__).resolve().parent / "veapi_probe_result.json"

# 错误码中文提示（来自 https://www.veapi.cn/apidoc/wendangzhinan/64）
ERR_HINT = {
    "10": "无会员卡或无对应接口权限的会员卡 -> 购买/领取会员卡（jd_search 需核心接口会员卡）",
    "11": "会员卡过期或点数不足 -> 续费会员卡",
    "15": "联盟官方底层返回错误 -> 看 msg",
    "26": "还没在会员中心授权 -> 登录 veapi.cn 会员中心 -> 授权管理 -> 京东联盟授权",
    "27": "授权过期 -> 会员中心重新授权",
    "28": "secret 参数错误",
    "30": "vekey 密钥错误",
    "6001": "参数不正确 -> 看 msg",
    "6008": "调用超频（日上限）",
    "6009": "调用超频（分钟上限）",
    "6019": "IP 未加白名单 -> 会员中心设置白名单",
    "6020": "未设置 IP 白名单",
    "7001": "权限不足 -> 提升会员卡权限",
    "7002": "测试权限不足或次数用完",
    "7700": "试用过期或试用数已用完",
    "9002": "API 不存在 -> 检查接口路径",
}

# 6.1 打分关心的字段（搜索接口文档里声明会返回的）
SEARCH_FIELDS = [
    "skuId", "skuName", "itemId", "materialUrl", "owner", "brandName", "shopName",
    "priceInfo", "purchasePriceInfo", "couponList", "comments", "goodCommentsShare",
    "inOrderCount30Days", "imageInfo", "categoryInfo", "commissionInfo",
    # 结构化参数（文档里搜索接口没列，探活确认）
    "paramDetailJson", "paramJson", "param",
]
# 大字段/图文详情接口可能返回的字段
BIGFIELD_FIELDS = [
    "paramDetailJson", "paramJson", "param", "baseBigFieldInfo", "bookBigFieldInfo",
    "videoBigFieldInfo", "detailImages", "imageInfo", "categoryInfo",
]


def get(url):
    req = Request(url, headers={"User-Agent": "evipick-probe/1.0"})
    with urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def show_error(step, resp):
    err = str(resp.get("error", ""))
    msg = resp.get("msg", "")
    print(f"  [错误] step={step} error={err} msg={msg}")
    hint = ERR_HINT.get(err)
    if hint:
        print(f"  [提示] {hint}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True)
    ap.add_argument("--keyword", default="iPhone 15")
    ap.add_argument("--page-size", type=int, default=5)
    args = ap.parse_args()
    result = {"keyword": args.keyword, "steps": {}}

    # ---- 1. 搜索 ----
    print(f"\n[1/2] 搜索 keyword={args.keyword!r}")
    try:
        search = get(SEARCH + "?" + urlencode({
            "vekey": args.key, "keyword": args.keyword, "pageSize": args.page_size,
        }))
    except Exception as e:
        print("[失败]", e); return 2
    result["steps"]["search"] = search

    if str(search.get("error", "0")) != "0":
        show_error("search", search)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n写入:", OUT)
        return 0

    data = search.get("data")
    items = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("list") or data.get("goods") or data.get("data") or []
        if not items and ("skuId" in data or "skuName" in data):
            items = [data]
    print(f"  候选数: {len(items)}")
    if not items:
        print("  [警告] error=0 但候选为空，原始返回前 800 字：")
        print(json.dumps(search, ensure_ascii=False, indent=2)[:800])
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    first = items[0]
    print("\n  搜索第 1 条返回字段（共 %d 个）:" % len(first))
    for k, v in first.items():
        s = str(v).replace("\n", " ")
        print("   -", k, ":", (s[:70] + "...") if len(s) > 70 else s)

    print("\n  6.1 关键字段命中（搜索接口）:")
    for f in SEARCH_FIELDS:
        hit = f in first
        extra = ("  " + str(first[f])[:70]) if hit else ""
        print(f"    {'OK ' if hit else 'NO '} {f}{extra}")

    # ---- 2. 大字段/详情 ----
    sku_id = first.get("skuId") or first.get("sku_id")
    item_id = first.get("itemId") or first.get("item_id")
    print(f"\n[2/2] 详情 skuId={sku_id!r} itemId={item_id!r}")
    detail = None
    if item_id:
        try:
            detail = get(BIGFIELD + "?" + urlencode({"vekey": args.key, "itemIds": item_id}))
            result["steps"]["bigfield_itemId"] = detail
            if str(detail.get("error", "0")) != "0":
                show_error("bigfield_itemId", detail)
                detail = None
        except Exception as e:
            print("  [itemId 失败]", e)
    if detail is None and sku_id:
        try:
            d2 = get(BIGFIELD + "?" + urlencode({"vekey": args.key, "skuIds": str(sku_id)}))
            result["steps"]["bigfield_skuId"] = d2
            if str(d2.get("error", "0")) == "0":
                detail = d2
            else:
                show_error("bigfield_skuId", d2)
        except Exception as e:
            print("  [skuId 失败]", e)

    if detail is not None:
        print("\n  详情顶层字段:", list(detail.keys()))
        print("  6.1 关键字段命中（详情接口）:")
        text = json.dumps(detail, ensure_ascii=False)
        for f in BIGFIELD_FIELDS:
            hit = (f in text)
            print(f"    {'OK ' if hit else 'NO '} {f}")
        print("\n  详情原始返回前 600 字：")
        print(text[:600])
    else:
        print("  [警告] 详情未拿到")

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n写入:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
