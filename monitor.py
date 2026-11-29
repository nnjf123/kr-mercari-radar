*import os
import re
import json
import time
import random
import statistics
import urllib.parse
import requests
from playwright.sync_api import sync_playwright

# ================= 主播选品与参数配置 =================
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "")
JPY_TO_CNY = 0.048          # 日元转人民币汇率参考
SHIPPING_FEE_BUFFER = 35    # 单件预估国际运费+手续费（人民币元）
DISCOUNT_THRESHOLD = 1.5   # 单品低于市场均价的折扣线（0.72 = 7.2折）
CACHE_EXPIRE_HOURS = 8      # 市场均价缓存有效期（小时）

HISTORY_FILE = "seen_items.json"
CACHE_FILE = "price_cache.json"

# 单品/系列监控词条（不含软胶）
SINGLE_KEYWORDS = [
    "仮面ライダー CSM",
    "真骨彫 仮面ライダー",
    "S.H.Figuarts 仮面ライダー",
    "SIC 仮面ライダー",
    "RAH 仮面ライダー",
    "装着変身 仮面ライダー",
    "R&M 仮面ライダー",
    "S.H.Figuarts バイク 仮面ライダー",
    "ポピニカ 仮面ライダー",
    "仮面ライダー マスクコレクション",
    "仮面ライダー ヘッド フィギュア",
    "RMW 仮面ライダー",
    "英雄勇像 仮面ライダー",
    "CONVERGE KAMEN RIDER",
    "コンバージ 仮面ライダー",
    "仮面ライダー DX 変身ベルト",
    "仮面ライダー DX 武器",
    "仮面ライダー メモリアル",
    "仮面ライダー コンプリートセレクション",
    "カプセム 仮面ライダー",
    "ゼッツドライバー DX",
    "ゴチゾウ 仮面ライダー",
    "レイズバックル DX",
    "ライドケミートレカ",
    "ガイアメモリ DX",
    "オーメダル DX",
    "ライドウォッチ DX",
    "プログライズキー DX",
    "ロックシード DX",
    "フルボトル DX",
    "ワンダーライドブック DX",
    "バイスタンプ DX",
    "一番くじ 仮面ライダー フィギュア",
    "掌動 仮面ライダー",
    "装動 仮面ライダー"
]

# 打包/套装监控词条（不含软胶）
BUNDLE_KEYWORDS = [
    "仮面ライダー まとめ売り",
    "仮面ライダー ベルト まとめ売り",
    "仮面ライダー おもちゃ まとめ売り",
    "真骨彫 セット",
    "S.H.Figuarts 仮面ライダー セット",
    "仮面ライダー 変身ベルト セット",
    "仮面ライダー アイテム まとめ売り",
    "仮面ライダー マスクコレクション まとめ売り",
    "コンバージ 仮面ライダー セット",
    "カプセム まとめ売り",
    "ゴチゾウ まとめ売り"
]
BUNDLE_MIN_PRICE = 2500     # 打包货最低价（日元）
BUNDLE_MAX_PRICE = 50000    # 打包货最高拿货预算（日元）

# 排除软胶及纯空盒、纯纸片/卡片/海报
COMMON_BLACKLIST = [
    "ソフビ", "ライダーヒーローシリーズ",
    "箱のみ", "空箱", "外箱", "説明書のみ",
    "カードのみ", "ガンバライド", "ガンバレジェンズ",
    "シールのみ", "ポスター", "チラシ", "カタログ"
]
# ====================================================


def load_json(filepath, default_val):
    if os.path.exists(filepath):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default_val
    return default_val


def save_json(filepath, data):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def send_wechat_notify(title, content):
    if not PUSHPLUS_TOKEN:
        print(f"[模拟推送] {title}")
        return
    url = "http://www.pushplus.plus/send"
    data = {
        "token": PUSHPLUS_TOKEN,
        "title": title,
        "content": content,
        "template": "html"
    }
    try:
        resp = requests.post(url, json=data, timeout=15)
        print(f"PushPlus 响应: {resp.text}")
    except Exception as e:
        print(f"微信推送失败: {e}")


def check_blacklist(title):
    return not any(bad in title for bad in COMMON_BLACKLIST)


def extract_condition_tags(title):
    tags = []
    if "未開封" in title:
        tags.append("未開封")
    if "新品" in title:
        tags.append("新品")
    if "美品" in title:
        tags.append("美品")
    if "輸送箱" in title:
        tags.append("带运输箱")
    if any(w in title for w in ["ジャンク", "破損", "難あり", "故障"]):
        tags.append("微瑕/战损")
    if any(w in title for w in ["パーツ", "部品", "バラ売り", "のみ"]):
        tags.append("零件/拆卖")
    return f"【{'/'.join(tags)}】" if tags else ""


def parse_price_and_title(item, link_el, item_id):
    aria_label = (link_el.get_attribute('aria-label') or "").strip()
    card_text = (item.inner_text() or "").strip()

    # 1. 多重策略提取价格
    price = 0
    for selector in ['[data-testid="price"]', 'span[class*="number"]', 'span[class*="price"]']:
        el = item.query_selector(selector)
        if el:
            digits = re.sub(r"[^\d]", "", el.inner_text() or "")
            if digits:
                price = int(digits)
                break

    if price == 0:
        for text_src in (aria_label, card_text):
            m = re.search(r"([\d,]+)\s*円|[¥￥]\s*([\d,]+)", text_src)
            if m:
                raw_num = (m.group(1) or m.group(2)).replace(",", "")
                if raw_num.isdigit():
                    price = int(raw_num)
                    break

    # 2. 多重策略提取标题
    if ' の画像' in aria_label:
        title = aria_label.split(' の画像')[0].strip()
    elif aria_label:
        title = re.sub(r"\s*[\d,]+\s*円.*$", "", aria_label).strip()
    else:
        lines = [ln.strip() for ln in card_text.splitlines() if ln.strip() and not re.match(r"^[¥￥\d,円\s]+$", ln)]
        title = lines[0] if lines else f"商品 {item_id}"

    return price, title


def scrape_mercari(page, keyword, status="on_sale"):
    encoded_kw = urllib.parse.quote(keyword)
    # 煤炉新版搜索页筛选状态参数：on_sale 对应販売中，sold_out 对应売り切れ
    status_param = "on_sale" if status == "on_sale" else "sold_out"
    url = f"https://jp.mercari.com/search?keyword={encoded_kw}&status={status_param}&sort=created_time&order=desc"

    for attempt in range(2):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=35000)
            # 滚动一下触发懒加载
            page.wait_for_timeout(2000)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.4)")
            page.wait_for_timeout(1500)
            break
        except Exception as e:
            if attempt == 1:
                print(f"⚠️ 访问失败 [{keyword}]: {e}")
                return []
            time.sleep(2)

    # 兼容多种卡片容器写法
    items = page.query_selector_all('li[data-testid="item-cell"], div[data-testid="item-cell"], [data-testid="search-result"] li, [data-testid="search-result"] > div')

    results = []
    seen_in_page = set()

    for item in items[:30]:
        try:
            link_el = item.query_selector('a[href*="/item/"], a[href*="/shops/product/"]')
            if not link_el:
                continue
            href = (link_el.get_attribute('href') or "").strip()
            if not href:
                continue

            clean_path = href.split('?')[0].rstrip('/')
            item_id = clean_path.split('/')[-1]
            if not item_id or item_id in seen_in_page:
                continue
            seen_in_page.add(item_id)

            full_url = f"https://jp.mercari.com{href}" if href.startswith("/") else href
            price, title = parse_price_and_title(item, link_el, item_id)

            if price > 0 and check_blacklist(title):
                results.append({
                    "id": item_id,
                    "title": title,
                    "price": price,
                    "url": full_url
                })
        except Exception:
            continue

    # 兜底：如果容器选择器没抓到，直接扫描页面上所有商品链接
    if not results:
        links = page.query_selector_all('a[href*="/item/"], a[href*="/shops/product/"]')
        for link_el in links[:30]:
            try:
                href = (link_el.get_attribute('href') or "").strip()
                clean_path = href.split('?')[0].rstrip('/')
                item_id = clean_path.split('/')[-1]
                if not item_id or item_id in seen_in_page:
                    continue
                seen_in_page.add(item_id)

                full_url = f"https://jp.mercari.com{href}" if href.startswith("/") else href
                parent = link_el.evaluate_handle("el => el.closest('li') || el.closest('div') || el.parentElement").as_element()
                price, title = parse_price_and_title(parent or link_el, link_el, item_id)

                if price > 0 and check_blacklist(title):
                    results.append({
                        "id": item_id,
                        "title": title,
                        "price": price,
                        "url": full_url
                    })
            except Exception:
                continue

    return results



def get_market_avg(page, keyword, price_cache):
    now = time.time()
    cached = price_cache.get(keyword)

    if cached and (now - cached["updated_at"] < CACHE_EXPIRE_HOURS * 3600):
        return cached["avg_price"], False

    print(f"🔄 校准均价: {keyword}")
    sold_items = scrape_mercari(page, keyword, status="sold_out")
    time.sleep(random.uniform(1.5, 3))

    if len(sold_items) >= 5:
        prices = sorted([x["price"] for x in sold_items])
        median_val = statistics.median(prices)
        clean_prices = [p for p in prices if p >= median_val * 0.45]
        avg_price = int(statistics.mean(clean_prices)) if len(clean_prices) >= 3 else int(median_val)
    else:
        avg_price = 4500

    price_cache[keyword] = {
        "avg_price": avg_price,
        "updated_at": now
    }
    return avg_price, True


def main():
    seen_list = load_json(HISTORY_FILE, [])
    seen_items = set(seen_list)
    price_cache = load_json(CACHE_FILE, {})

    seen_updated = False
    cache_updated = False
    found_deals = []
    total_fetched = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            locale="ja-JP",
            timezone_id="Asia/Tokyo"
        )
        page = context.new_page()

        # 1. 单品扫描
        for kw in SINGLE_KEYWORDS:
            market_avg, did_update = get_market_avg(page, kw, price_cache)
            if did_update:
                cache_updated = True

            target_price = int(market_avg * DISCOUNT_THRESHOLD)
            on_sale_items = scrape_mercari(page, kw, status="on_sale")
            total_fetched += len(on_sale_items)

            for item in on_sale_items:
                if item["id"] in seen_items:
                    continue
                seen_items.add(item["id"])
                seen_updated = True

                if 500 <= item["price"] <= target_price:
                    cny_price = round(item["price"] * JPY_TO_CNY, 1)
                    est_landed = round(cny_price + SHIPPING_FEE_BUFFER, 1)
                    cny_avg = round(market_avg * JPY_TO_CNY, 1)
                    discount = round((item["price"] / market_avg) * 10, 1)
                    cond_tag = extract_condition_tags(item["title"])

                    card_html = (
                        f"<div style='border-left:4px solid #ff2442;padding-left:10px;margin-bottom:16px;'>"
                        f"<b>🔥【单品 {discount}折】{cond_tag} {item['title']}</b><br>"
                        f"💰 煤炉价：<b style='color:#ff2442;font-size:16px;'>{item['price']} 円</b> (约 ¥{cny_price} | 预估到手约 <b>¥{est_landed}</b>)<br>"
                        f"📊 均价参考：{market_avg} 円 (约 ¥{cny_avg}) | 词条：{kw}<br>"
                        f"👉 <a href='{item['url']}'>复制/打开煤炉链接</a>"
                        f"</div>"
                    )
                    found_deals.append(card_html)

            time.sleep(random.uniform(1.5, 3))

        # 2. 打包扫描
        for kw in BUNDLE_KEYWORDS:
            bundle_items = scrape_mercari(page, kw, status="on_sale")
            total_fetched += len(bundle_items)

            for item in bundle_items:
                if item["id"] in seen_items:
                    continue
                seen_items.add(item["id"])
                seen_updated = True

                if BUNDLE_MIN_PRICE <= item["price"] <= BUNDLE_MAX_PRICE:
                    cny_price = round(item["price"] * JPY_TO_CNY, 1)
                    cond_tag = extract_condition_tags(item["title"])

                    card_html = (
                        f"<div style='border-left:4px solid #1890ff;padding-left:10px;margin-bottom:16px;'>"
                        f"<b>📦【退坑打包】{cond_tag} {item['title']}</b><br>"
                        f"💰 整批价：<b style='color:#1890ff;font-size:16px;'>{item['price']} 円</b> (约 <b>¥{cny_price}</b> 元，国际运费视箱重另算)<br>"
                        f"🏷️ 词条：{kw}<br>"
                        f"👉 <a href='{item['url']}'>点此看主图清点数量</a>"
                        f"</div>"
                    )
                    found_deals.append(card_html)

            time.sleep(random.uniform(1.5, 3))

        browser.close()

    print(f"📊 本轮扫描统计：共解析在售商品 {total_fetched} 条，命中推荐 {len(found_deals)} 条。")

    if found_deals:
        total_count = len(found_deals)
        summary_title = f"🚨假面骑士扫货雷达：新发现 {total_count} 个好价/打包货！"
        summary_body = (
            f"<p>本轮共扫描全品类 46 组词条（已排除软胶），为你筛选出以下高性价比货源（长按链接复制即可去挖煤姬下单）：</p><hr>"
            + "".join(found_deals[:15])
        )
        if total_count > 15:
            summary_body += f"<p><i>注：本轮共发现 {total_count} 条，以上展示前 15 条最新货源。</i></p>"

        send_wechat_notify(summary_title, summary_body)
        print(f"✅ 已合并推送 {total_count} 条好价到微信！")
    else:
        print("本轮未发现符合条件的新好价。")

    if seen_updated:
        save_json(HISTORY_FILE, list(seen_items)[-3500:])
    if cache_updated:
        save_json(CACHE_FILE, price_cache)


if __name__ == "__main__":
    main()
