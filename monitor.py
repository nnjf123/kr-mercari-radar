import json
import os
import random
import re
import statistics
import time
import urllib.parse

from playwright.sync_api import sync_playwright
import requests

# ================= 主播选品与参数配置 =================
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "")
JPY_TO_CNY = 0.048  # 日元转人民币汇率参考
SHIPPING_FEE_BUFFER = 35  # 单件预估国际运费+手续费（人民币元，供算成本参考）
DISCOUNT_THRESHOLD = 0.72  # 单品低于煤炉市场均价的折扣线（0.72 = 7.2折）

SINGLE_MIN_PRICE = 1800  # 单品最低日元价（过滤低价零碎零件/配件）
SINGLE_MAX_PRICE = 120000  # 单品最高日元价

CACHE_EXPIRE_HOURS = 8  # 煤炉均价缓存有效期（小时）
WECHAT_BATCH_SIZE = 15  # 每条微信消息最多展示商品数（超出自动拆多条）

HISTORY_FILE = "seen_items.json"
CACHE_FILE = "price_cache.json"

# 单品/系列监控词条（已去除CSM、已排除软胶）
SINGLE_KEYWORDS = [
    # 可动人偶线
    "真骨彫 仮面ライダー",
    "S.H.Figuarts 仮面ライダー",
    "SIC 仮面ライダー",
    "RAH 仮面ライダー",
    # 经典平成/昭和老物系列
    "装着変身 仮面ライダー",
    "R&M 仮面ライダー",
    # 摩托车 & 波比尼卡载具
    "S.H.Figuarts バイク 仮面ライダー",
    "ポピニカ 仮面ライダー",
    # 头雕 & 景品大比例 & CONVERGE 盒蛋
    "仮面ライダー マスクコレクション",
    "仮面ライダー ヘッド フィギュア",
    "RMW 仮面ライダー",
    "英雄勇像 仮面ライダー",
    "CONVERGE KAMEN RIDER",
    "コンバージ 仮面ライダー",
    # 声光变身器 & 武器 & 纪念版
    "仮面ライダー DX 変身ベルト",
    "仮面ライダー DX 武器",
    "仮面ライダー メモリアル",
    # 新番/热门联动道具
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
    # 一番赏 & 掌动/装动食玩
    "一番くじ 仮面ライダー フィギュア",
    "掌動 仮面ライダー",
    "装動 仮面ライダー",
]

# 打包/套装监控词条（已排除软胶）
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
    "ゴチゾウ まとめ売り",
]
BUNDLE_MIN_PRICE = 3000  # 打包货最低价（日元）
BUNDLE_MAX_PRICE = 60000  # 打包货最高拿货预算（日元）

# 强力过滤：软胶、纯空盒/说明书/卡片海报 + 各类零件/替换件/配件/拆件 + CSM相关
COMMON_BLACKLIST = [
    "CSM",
    "csm",
    "コンプリートセレクション",
    # 软胶与纸片/空盒
    "ソフビ",
    "ライダーヒーローシリーズ",
    "箱のみ",
    "空箱",
    "外箱",
    "説明書のみ",
    "取扱説明書",
    "カードのみ",
    "ガンバライド",
    "ガンバレジェンズ",
    "シールのみ",
    "ポスター",
    "チラシ",
    "カタログ",
    # 零件 / 替换件 / 配件 / 拆卖
    "パーツ",
    "部品",
    "ジャンクパーツ",
    "バラ売り",
    "切り売り",
    "交換用",
    "替换用",
    "手首",
    "握り手",
    "開き手",
    "台座",
    "スタンド",
    "支柱",
    "エフェクト",
    "ジョイント",
    "ベルト帯",
    "ベルト留め",
    "のみ",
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
      "template": "html",
  }
  try:
    resp = requests.post(url, json=data, timeout=15)
    print(f"PushPlus 响应: {resp.text}")
  except Exception as e:
    print(f"微信推送失败: {e}")


def check_blacklist(title, is_bundle=False):
  if not title:
    return False
  for bad in COMMON_BLACKLIST:
    if is_bundle and bad in (
        "パーツ",
        "部品",
        "手首",
        "台座",
        "スタンド",
        "支柱",
        "ジョイント",
        "ベルト帯",
    ):
      continue
    if bad in title:
      return False
  return True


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
  return f"【{'/'.join(tags)}】" if tags else ""


def parse_price_and_title(item, link_el, item_id):
  aria_label = (link_el.get_attribute("aria-label") or "").strip()
  card_text = (item.inner_text() or "").strip() if item else ""

  price = 0
  if item:
    for selector in [
        '[data-testid="price"]',
        'span[class*="number"]',
        'span[class*="price"]',
    ]:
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

  if " の画像" in aria_label:
    title = aria_label.split(" の画像")[0].strip()
  elif aria_label:
    title = re.sub(r"\s*[\d,]+\s*円.*$", "", aria_label).strip()
  else:
    lines = [
        ln.strip()
        for ln in card_text.splitlines()
        if ln.strip() and not re.match(r"^[¥￥\d,円\s]+$", ln)
    ]
    title = lines[0] if lines else f"商品 {item_id}"

  return price, title


def scrape_mercari(page, keyword, status="on_sale", is_bundle=False):
  encoded_kw = urllib.parse.quote(keyword)
  status_param = "on_sale" if status == "on_sale" else "sold_out"
  url = (
      f"https://jp.mercari.com/search?keyword={encoded_kw}"
      f"&status={status_param}&sort=created_time&order=desc"
  )

  api_items = []

  def handle_response(response):
    try:
      if (
          "api.mercari.jp" in response.url
          and "search" in response.url
          and response.status == 200
      ):
        data = response.json()
        items_list = data.get("items", [])
        if items_list:
          api_items.extend(items_list)
    except Exception:
      pass

  page.on("response", handle_response)

  for attempt in range(2):
    try:
      page.goto(url, wait_until="networkidle", timeout=35000)
      page.wait_for_timeout(1500)
      if api_items:
        break
    except Exception as e:
      if attempt == 1:
        print(f"⚠️ 访问异常 [{keyword}]: {e}")
      time.sleep(2)

  page.remove_listener("response", handle_response)

  results = []
  seen_in_page = set()

  for raw in api_items[:40]:
    try:
      item_id = str(raw.get("id", "")).strip()
      title = str(raw.get("name", "")).strip()
      price = int(raw.get("price", 0))
      if not item_id or item_id in seen_in_page or price <= 0:
        continue
      seen_in_page.add(item_id)

      if check_blacklist(title, is_bundle=is_bundle):
        item_url = (
            f"https://jp.mercari.com/shops/product/{item_id}"
            if raw.get("itemType") == "ITEM_TYPE_BEYOND"
            else f"https://jp.mercari.com/item/{item_id}"
        )
        results.append({
            "id": item_id,
            "title": title,
            "price": price,
            "url": item_url,
        })
    except Exception:
      continue

  if not results:
    links = page.query_selector_all(
        'a[href*="/item/"], a[href*="/shops/product/"]'
    )
    for link_el in links[:40]:
      try:
        href = (link_el.get_attribute("href") or "").strip()
        clean_path = href.split("?")[0].rstrip("/")
        item_id = clean_path.split("/")[-1]
        if not item_id or item_id in seen_in_page:
          continue
        seen_in_page.add(item_id)

        full_url = (
            f"https://jp.mercari.com{href}" if href.startswith("/") else href
        )
        parent_handle = link_el.evaluate_handle(
            "el => el.closest('li') || el.closest('div') || el.parentElement"
        )
        parent_el = parent_handle.as_element() if parent_handle else None
        price, title = parse_price_and_title(
            parent_el or link_el, link_el, item_id
        )

        if price > 0 and check_blacklist(title, is_bundle=is_bundle):
          results.append({
              "id": item_id,
              "title": title,
              "price": price,
              "url": full_url,
          })
      except Exception:
        continue

  return results


def get_market_avg(page, keyword, price_cache):
  now = time.time()
  cached = price_cache.get(keyword)

  if cached and (now - cached["updated_at"] < CACHE_EXPIRE_HOURS * 3600):
    return cached["avg_price"], False

  print(f"🔄 校准煤炉均价: {keyword}")
  sold_items = scrape_mercari(page, keyword, status="sold_out", is_bundle=False)
  time.sleep(random.uniform(1.5, 3))

  valid_prices = [x["price"] for x in sold_items if x["price"] >= SINGLE_MIN_PRICE]
  if len(valid_prices) >= 5:
    prices = sorted(valid_prices)
    median_val = statistics.median(prices)
    clean_prices = [p for p in prices if p >= median_val * 0.5]
    avg_price = (
        int(statistics.mean(clean_prices))
        if len(clean_prices) >= 3
        else int(median_val)
    )
  else:
    avg_price = 4500

  price_cache[keyword] = {"avg_price": avg_price, "updated_at": now}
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
    browser = p.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled"],
    )
    context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            " (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        ),
        locale="ja-JP",
        timezone_id="Asia/Tokyo",
        viewport={"width": 1280, "height": 800},
    )
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    page = context.new_page()

    # 1. 全品类单品捡漏
    for kw in SINGLE_KEYWORDS:
      market_avg, did_update = get_market_avg(page, kw, price_cache)
      if did_update:
        cache_updated = True

      target_price = min(int(market_avg * DISCOUNT_THRESHOLD), SINGLE_MAX_PRICE)
      on_sale_items = scrape_mercari(
          page, kw, status="on_sale", is_bundle=False
      )
      total_fetched += len(on_sale_items)

      for item in on_sale_items:
        if item["id"] not in seen_items:
          seen_items.add(item["id"])
          seen_updated = True

        if SINGLE_MIN_PRICE <= item["price"] <= target_price:
          cny_price = round(item["price"] * JPY_TO_CNY, 1)
          est_landed = round(cny_price + SHIPPING_FEE_BUFFER, 1)
          cny_avg = round(market_avg * JPY_TO_CNY, 1)
          discount = round((item["price"] / market_avg) * 10, 1)
          cond_tag = extract_condition_tags(item["title"])

          card_html = (
              "<div"
              " style='border-left:4px solid #ff2442;padding-left:10px;margin-bottom:16px;'>"
              f"<b>🔥【单品 {discount}折】{cond_tag} {item['title']}</b><br>"
              "💰 煤炉价：<b style='color:#ff2442;font-size:16px;'>"
              f"{item['price']} 円</b> (约 ¥{cny_price} | 预估到手约"
              f" <b>¥{est_landed}</b>)<br>📊 煤炉均价：{market_avg} 円 (约"
              f" ¥{cny_avg}) | 词条：{kw}<br>👉 <a"
              f" href='{item['url']}'>复制/打开煤炉链接</a></div>"
          )
          found_deals.append(card_html)

      time.sleep(random.uniform(1.5, 3))

    # 2. 退坑打包/大货扫货
    for kw in BUNDLE_KEYWORDS:
      bundle_items = scrape_mercari(
          page, kw, status="on_sale", is_bundle=True
      )
      total_fetched += len(bundle_items)

      for item in bundle_items:
        if item["id"] not in seen_items:
          seen_items.add(item["id"])
          seen_updated = True

        if BUNDLE_MIN_PRICE <= item["price"] <= BUNDLE_MAX_PRICE:
          cny_price = round(item["price"] * JPY_TO_CNY, 1)
          cond_tag = extract_condition_tags(item["title"])

          card_html = (
              "<div"
              " style='border-left:4px solid #1890ff;padding-left:10px;margin-bottom:16px;'>"
              f"<b>📦【退坑打包】{cond_tag} {item['title']}</b><br>"
              "💰 整批价：<b style='color:#1890ff;font-size:16px;'>"
              f"{item['price']} 円</b> (约 <b>¥{cny_price}</b>"
              f" 元，国际运费视箱重另算)<br>🏷️ 词条：{kw}<br>👉 <a"
              f" href='{item['url']}'>点此看主图清点数量</a></div>"
          )
          found_deals.append(card_html)

      time.sleep(random.uniform(1.5, 3))

    browser.close()

  print(
      f"📊 本轮扫描统计：共解析在售商品 {total_fetched} 条，命中推荐"
      f" {len(found_deals)} 条。"
  )

  if found_deals:
    total_count = len(found_deals)
    total_batches = (
        total_count + WECHAT_BATCH_SIZE - 1
    ) // WECHAT_BATCH_SIZE
    for i in range(0, total_count, WECHAT_BATCH_SIZE):
      batch = found_deals[i : i + WECHAT_BATCH_SIZE]
      batch_num = i // WECHAT_BATCH_SIZE + 1
      page_tag = (
          f" ({batch_num}/{total_batches})" if total_batches > 1 else ""
      )
      summary_title = (
          f"🚨假面骑士扫货雷达{page_tag}：新发现 {total_count} 个好价/打包货！"
      )
      summary_body = (
          "<p>本轮按<b>强过滤零件 + 煤炉7.2折低价</b>筛选（已排除CSM与软胶），长按链接复制即可去挖煤姬下单：</p><hr>"
          + "".join(batch)
      )
      send_wechat_notify(summary_title, summary_body)
      time.sleep(1)
    print(f"✅ 已分 {total_batches} 条消息推送共 {total_count} 条好价到微信！")
  else:
    print("本轮未发现符合条件的新好价。")

  if seen_updated:
    save_json(HISTORY_FILE, list(seen_items)[-3500:])
  if cache_updated:
    save_json(CACHE_FILE, price_cache)


if __name__ == "__main__":
  main()
