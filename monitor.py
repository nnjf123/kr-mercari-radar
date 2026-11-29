import json
import os
import random
import re
import statistics
import time
import urllib.parse

from playwright.sync_api import sync_playwright
import requests

# ================= 主播选品与跨国比价参数配置 =================
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "")
XIANYU_COOKIE = os.environ.get("XIANYU_COOKIE", "").strip()

JPY_TO_CNY = 0.048  # 日元转人民币汇率参考
SHIPPING_FEE_BUFFER = 35  # 单件预估国际运费+手续费（人民币元）
DISCOUNT_THRESHOLD = 0.72  # 单品低于煤炉市场均价的折扣线（0.72 = 7.2折）
MIN_XIANYU_PROFIT = 80  # 对比闲鱼最低预估净毛利（人民币元）

CACHE_EXPIRE_HOURS = 8  # 煤炉均价缓存有效期（小时）
XIANYU_CACHE_HOURS = 12  # 闲鱼均价缓存有效期（小时）
WECHAT_BATCH_SIZE = 15  # 每条微信消息最多展示商品数（超出自动拆多条）

HISTORY_FILE = "seen_items.json"
CACHE_FILE = "price_cache.json"
XIANYU_CACHE_FILE = "xianyu_cache.json"

# 单品/系列监控词条（已排除软胶）
SINGLE_KEYWORDS = [
    # 高端成人线 & 可动人偶
    "仮面ライダー CSM",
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
    "仮面ライダー コンプリートセレクション",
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

# 日文词条 -> 闲鱼中文搜索词映射表
XIANYU_KEYWORD_MAP = {
    "仮面ライダー CSM": "假面骑士 CSM",
    "真骨彫 仮面ライダー": "真骨雕 假面骑士",
    "S.H.Figuarts 仮面ライダー": "SHF 假面骑士",
    "SIC 仮面ライダー": "SIC 假面骑士",
    "RAH 仮面ライダー": "RAH 假面骑士",
    "装着変身 仮面ライダー": "装着变身 假面骑士",
    "R&M 仮面ライダー": "R&M 假面骑士",
    "S.H.Figuarts バイク 仮面ライダー": "SHF 假面骑士 摩托",
    "ポピニカ 仮面ライダー": "波比尼卡 假面骑士",
    "仮面ライダー マスクコレクション": "假面骑士 面具收藏",
    "仮面ライダー ヘッド フィギュア": "假面骑士 头雕",
    "RMW 仮面ライダー": "RMW 假面骑士",
    "英雄勇像 仮面ライダー": "英雄勇像 假面骑士",
    "CONVERGE KAMEN RIDER": "CONVERGE 假面骑士",
    "コンバージ 仮面ライダー": "假面骑士 盒蛋",
    "仮面ライダー DX 変身ベルト": "假面骑士 DX 腰带",
    "仮面ライダー DX 武器": "假面骑士 DX 武器",
    "仮面ライダー メモリアル": "假面骑士 纪念版",
    "仮面ライダー コンプリートセレクション": "假面骑士 成人腰带",
    "カプセム 仮面ライダー": "假面骑士 胶囊",
    "ゼッツドライバー DX": "假面骑士 Zeztz 驱动器",
    "ゴチゾウ 仮面ライダー": "假面骑士 饱藏",
    "レイズバックル DX": "假面骑士 带扣",
    "ライドケミートレカ": "假面骑士 凯米卡",
    "ガイアメモリ DX": "假面骑士 记忆体",
    "オーメダル DX": "假面骑士 硬币",
    "ライドウォッチ DX": "假面骑士 表盘",
    "プログライズキー DX": "假面骑士 升华密钥",
    "ロックシード DX": "假面骑士 锁种",
    "フルボトル DX": "假面骑士 满装瓶",
    "ワンダーライドブック DX": "假面骑士 奇幻书",
    "バイスタンプ DX": "假面骑士 印章",
    "一番くじ 仮面ライダー フィギュア": "假面骑士 一番赏",
    "掌動 仮面ライダー": "假面骑士 掌动",
    "装動 仮面ライダー": "假面骑士 装动",
}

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
BUNDLE_MIN_PRICE = 2500  # 打包货最低价（日元）
BUNDLE_MAX_PRICE = 50000  # 打包货最高拿货预算（日元）

# 排除软胶及纯空盒、纯纸片/卡片/海报（保留零件与微瑕/战损）
COMMON_BLACKLIST = [
    "ソフビ",
    "ライダーヒーローシリーズ",
    "箱のみ",
    "空箱",
    "外箱",
    "説明書のみ",
    "カードのみ",
    "ガンバライド",
    "ガンバレジェンズ",
    "シールのみ",
    "ポスター",
    "チラシ",
    "カタログ",
]
# ============================================================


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


def scrape_mercari(page, keyword, status="on_sale"):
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

  for raw in api_items[:30]:
    try:
      item_id = str(raw.get("id", "")).strip()
      title = str(raw.get("name", "")).strip()
      price = int(raw.get("price", 0))
      if not item_id or item_id in seen_in_page or price <= 0:
        continue
      seen_in_page.add(item_id)

      if check_blacklist(title):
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
    for link_el in links[:30]:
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

        if price > 0 and check_blacklist(title):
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
  sold_items = scrape_mercari(page, keyword, status="sold_out")
  time.sleep(random.uniform(1.5, 3))

  if len(sold_items) >= 5:
    prices = sorted([x["price"] for x in sold_items])
    median_val = statistics.median(prices)
    clean_prices = [p for p in prices if p >= median_val * 0.45]
    avg_price = (
        int(statistics.mean(clean_prices))
        if len(clean_prices) >= 3
        else int(median_val)
    )
  else:
    avg_price = 4500

  price_cache[keyword] = {"avg_price": avg_price, "updated_at": now}
  return avg_price, True


def _extract_prices_from_xianyu_json(data, collected_prices):
  if isinstance(data, dict):
    for k, v in data.items():
      if k in ("price", "soldPrice", "auctionPrice", "itemPrice"):
        try:
          val = float(str(v).replace("¥", "").replace(",", "").strip())
          if 15 <= val <= 20000:
            collected_prices.append(val)
        except Exception:
          pass
      else:
        _extract_prices_from_xianyu_json(v, collected_prices)
  elif isinstance(data, list):
    for elem in data:
      _extract_prices_from_xianyu_json(elem, collected_prices)


def get_xianyu_avg(xy_page, jp_keyword, xianyu_cache):
  now = time.time()
  cached = xianyu_cache.get(jp_keyword)
  if cached and (now - cached["updated_at"] < XIANYU_CACHE_HOURS * 3600):
    return cached.get("avg_cny"), False

  cn_keyword = XIANYU_KEYWORD_MAP.get(jp_keyword)
  if not cn_keyword:
    xianyu_cache[jp_keyword] = {"avg_cny": None, "updated_at": now}
    return None, True

  encoded_kw = urllib.parse.quote(cn_keyword)
  url = f"https://www.goofish.com/search?q={encoded_kw}"
  api_prices = []

  def handle_xy_response(response):
    try:
      if "goofish.com" in response.url and response.status == 200:
        ctype = response.headers.get("content-type", "")
        if "json" in ctype or "mtop" in response.url:
          _extract_prices_from_xianyu_json(response.json(), api_prices)
    except Exception:
      pass

  xy_page.on("response", handle_xy_response)
  try:
    xy_page.goto(url, wait_until="domcontentloaded", timeout=25000)
    xy_page.wait_for_timeout(2000)
  except Exception:
    pass
  xy_page.remove_listener("response", handle_xy_response)

  # DOM 价格兜底提取
  if not api_prices:
    try:
      body_text = xy_page.inner_text("body") or ""
      matches = re.findall(r"[¥￥]\s*([1-9]\d{1,4}(?:\.\d{1,2})?)", body_text)
      for m in matches[:40]:
        val = float(m)
        if 15 <= val <= 20000:
          api_prices.append(val)
    except Exception:
      pass

  avg_cny = None
  if len(api_prices) >= 3:
    prices = sorted(api_prices)
    median_val = statistics.median(prices)
    clean_prices = [p for p in prices if 0.4 * median_val <= p <= 2.5 * median_val]
    if clean_prices:
      avg_cny = round(statistics.mean(clean_prices), 1)

  xianyu_cache[jp_keyword] = {"avg_cny": avg_cny, "updated_at": now}
  return avg_cny, True


def parse_cookie_header(cookie_str):
  cookies = []
  for part in cookie_str.split(";"):
    part = part.strip()
    if "=" in part:
      name, val = part.split("=", 1)
      name, val = name.strip(), val.strip()
      if name:
        cookies.append({
            "name": name,
            "value": val,
            "domain": ".goofish.com",
            "path": "/",
        })
  return cookies


def main():
  seen_list = load_json(HISTORY_FILE, [])
  seen_items = set(seen_list)
  price_cache = load_json(CACHE_FILE, {})
  xianyu_cache = load_json(XIANYU_CACHE_FILE, {})

  seen_updated = False
  cache_updated = False
  xy_cache_updated = False
  found_deals = []
  total_fetched = 0

  with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled"],
    )

    # 煤炉上下文
    jp_context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            " (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        ),
        locale="ja-JP",
        timezone_id="Asia/Tokyo",
        viewport={"width": 1280, "height": 800},
    )
    jp_context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    jp_page = jp_context.new_page()

    # 闲鱼比价上下文
    xy_context = browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            " (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        ),
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1280, "height": 800},
    )
    xy_context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    if XIANYU_COOKIE:
      parsed_cookies = parse_cookie_header(XIANYU_COOKIE)
      if parsed_cookies:
        xy_context.add_cookies(parsed_cookies)
    xy_page = xy_context.new_page()

    # 1. 全品类单品捡漏（煤炉折扣 + 闲鱼毛利 >= 80 元双门槛）
    for kw in SINGLE_KEYWORDS:
      market_avg, did_update = get_market_avg(jp_page, kw, price_cache)
      if did_update:
        cache_updated = True

      target_price = int(market_avg * DISCOUNT_THRESHOLD)
      on_sale_items = scrape_mercari(jp_page, kw, status="on_sale")
      total_fetched += len(on_sale_items)

      # 仅当当前词条有潜在低价单品时，才去查/读闲鱼参考均价
      candidate_items = [
          x for x in on_sale_items if 500 <= x["price"] <= target_price
      ]
      xianyu_avg_cny = None
      if candidate_items:
        xianyu_avg_cny, xy_updated = get_xianyu_avg(xy_page, kw, xianyu_cache)
        if xy_updated:
          xy_cache_updated = True
        time.sleep(random.uniform(1.0, 2.0))

      for item in on_sale_items:
        if item["id"] not in seen_items:
          seen_items.add(item["id"])
          seen_updated = True

        if 500 <= item["price"] <= target_price:
          cny_price = round(item["price"] * JPY_TO_CNY, 1)
          est_landed = round(cny_price + SHIPPING_FEE_BUFFER, 1)
          cny_avg = round(market_avg * JPY_TO_CNY, 1)
          discount = round((item["price"] / market_avg) * 10, 1)
          cond_tag = extract_condition_tags(item["title"])

          # 闲鱼比价判断：若拿到闲鱼参考均价，则必须满足预估净毛利 >= 80 元
          est_profit = None
          if xianyu_avg_cny is not None:
            est_profit = round(xianyu_avg_cny - est_landed, 1)
            if est_profit < MIN_XIANYU_PROFIT:
              continue

          if est_profit is not None:
            profit_line = (
                f"🇨🇳 闲鱼参考均价：<b>¥{xianyu_avg_cny}</b> | "
                f"💵 预估净毛利：<b style='color:#16a34a;'>+¥{est_profit}</b><br>"
            )
          else:
            profit_line = "🇨🇳 闲鱼参考均价：<i>暂未抓到/降级按煤炉折扣放行</i><br>"

          card_html = (
              "<div"
              " style='border-left:4px solid #ff2442;padding-left:10px;margin-bottom:16px;'>"
              f"<b>🔥【单品 {discount}折】{cond_tag} {item['title']}</b><br>"
              "💰 煤炉价：<b style='color:#ff2442;font-size:16px;'>"
              f"{item['price']} 円</b> (约 ¥{cny_price} | 预估到手约"
              f" <b>¥{est_landed}</b>)<br>{profit_line}📊"
              f" 煤炉均价：{market_avg} 円 (约 ¥{cny_avg}) | 词条：{kw}<br>👉 <a"
              f" href='{item['url']}'>复制/打开煤炉链接</a></div>"
          )
          found_deals.append(card_html)

      time.sleep(random.uniform(1.5, 3))

    # 2. 退坑打包/大货扫货
    for kw in BUNDLE_KEYWORDS:
      bundle_items = scrape_mercari(jp_page, kw, status="on_sale")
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
      f"📊 本轮扫描统计：共解析在售商品 {total_fetched} 条，通过双重比价命中"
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
          f"🚨假面骑士扫货雷达{page_tag}：发现 {total_count} 个高利润好价！"
      )
      summary_body = (
          "<p>本轮按<b>煤炉折扣 + 闲鱼净毛利≥80元</b>筛选（已排除软胶），长按链接复制即可去挖煤姬下单：</p><hr>"
          + "".join(batch)
      )
      send_wechat_notify(summary_title, summary_body)
      time.sleep(1)
    print(f"✅ 已分 {total_batches} 条消息推送共 {total_count} 条好价到微信！")
  else:
    print("本轮未发现同时满足煤炉折扣与闲鱼毛利门槛的新好价。")

  if seen_updated:
    save_json(HISTORY_FILE, list(seen_items)[-3500:])
  if cache_updated:
    save_json(CACHE_FILE, price_cache)
  if xy_cache_updated:
    save_json(XIANYU_CACHE_FILE, xianyu_cache)


if __name__ == "__main__":
  main()
