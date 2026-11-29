import json
import os
import random
import re
import statistics
import time
import urllib.parse

from playwright.sync_api import sync_playwright
import requests

# ================= 主播选品与单品比价参数配置 =================
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "")
JPY_TO_CNY = 0.048  # 日元转人民币汇率参考
SHIPPING_FEE_BUFFER = 35  # 单件预估国际运费+手续费（人民币元）

DISCOUNT_THRESHOLD = 0.65  # 低于【该单品自身成交中位数】的折扣线（0.65 = 6.5折）
SINGLE_MIN_PRICE = 1500  # 单品最低日元价（过滤零碎配件）
SINGLE_MAX_PRICE = 18000  # 单品最高日元价

BUNDLE_MIN_PRICE = 2500  # 打包货最低日元价
BUNDLE_MAX_PRICE = 22000  # 打包货最高拿货预算

ITEM_CACHE_HOURS = 24  # 单个品成交价缓存有效期（小时）
MAX_ITEM_PRICE_LOOKUPS = 45  # 单轮最多新查几个具体单品的已售行情
MAX_RUNTIME_SECONDS = 21 * 60  # 单轮安全运行时长上限（21分钟）
WECHAT_BATCH_SIZE = 15  # 每条微信消息最多展示商品数（超出自动拆多条）

HISTORY_FILE = "seen_items.json"
ITEM_CACHE_FILE = "item_price_cache.json"

# 单品入口扫描词条（成品人偶/拼装/合金/雕像/载具/头雕/盒蛋/食玩，排除CSM与DX腰带道具）
SINGLE_KEYWORDS = [
    # 核心可动与魂限人偶线
    "真骨彫 仮面ライダー",
    "S.H.Figuarts 仮面ライダー",
    "S.H.Figuarts 仮面ライダー 怪人",
    "フィギュアーツ 仮面ライダー",
    "魂ウェブ商店 仮面ライダー",
    "SIC 仮面ライダー",
    "S.I.C. 仮面ライダー",
    # 1/6 布衣可动 & 大比例/大师高端雕像
    "RAH 仮面ライダー",
    "リアルアクションヒーローズ 仮面ライダー",
    "RMW 仮面ライダー",
    "メガハウス 仮面ライダー",
    "アートワークスモンスターズ 仮面ライダー",
    # 拼装模型线
    "Figure-rise Standard 仮面ライダー",
    "プラモデル 仮面ライダー",
    # 经典平成/昭和合金与老物系列
    "装着変身 仮面ライダー",
    "装着変身EX 仮面ライダー",
    "R&M 仮面ライダー",
    "超合金 仮面ライダー",
    "超合金魂 仮面ライダー",
    "ポピー 仮面ライダー",
    # 摩托车 & 波比尼卡载具
    "S.H.Figuarts バイク 仮面ライダー",
    "マシン 仮面ライダー フィギュア",
    "ポピニカ 仮面ライダー",
    # 头雕 & 景品/WCF/MASTERLISE
    "仮面ライダー マスクコレクション",
    "仮面ライダー ヘッド フィギュア",
    "英雄勇像 仮面ライダー",
    "MASTERLISE 仮面ライダー",
    "造型師×写真家 仮面ライダー",
    "ワールドコレクタブルフィギュア 仮面ライダー",
    "WCF 仮面ライダー",
    # 高精盒蛋 & 掌动/装动食玩
    "CONVERGE KAMEN RIDER",
    "コンバージ 仮面ライダー",
    "HDM創絶 仮面ライダー",
    "アルティメットソリッド 仮面ライダー",
    "モーションリバイブ 仮面ライダー",
    "DG 仮面ライダー",
    "一番くじ 仮面ライダー フィギュア",
    "掌動 仮面ライダー",
    "SHODO 仮面ライダー",
    "SHODO-X 仮面ライダー",
    "SHODO-O 仮面ライダー",
    "装動 仮面ライダー",
    "SO-DO 仮面ライダー",
    "装動 CHRONICLE 仮面ライダー",
    "SO-DO CHRONICLE 仮面ライダー",
]

# 打包/套装监控词条（全面扩充退坑/成套/整批出货词条，排除腰带道具打包）
BUNDLE_KEYWORDS = [
    # 真骨彫 & SHF / フィギュアーツ 打包/成套
    "真骨彫 セット",
    "真骨彫 まとめ売り",
    "S.H.Figuarts 仮面ライダー セット",
    "S.H.Figuarts 仮面ライダー まとめ売り",
    "フィギュアーツ 仮面ライダー まとめ売り",
    "フィギュアーツ 仮面ライダー セット",
    # SIC / 装着変身 / 超合金 / 拼装 打包/成套
    "S.I.C. 仮面ライダー セット",
    "SIC まとめ売り",
    "装着変身 セット",
    "装着変身 まとめ売り",
    "超合金 仮面ライダー セット",
    "Figure-rise Standard 仮面ライダー セット",
    # 载具 / 头雕 / 景品 / WCF / 一番赏 打包/成套
    "仮面ライダー バイク フィギュア まとめ売り",
    "仮面ライダー フィギュア まとめ売り",
    "仮面ライダー フィギュア セット",
    "仮面ライダー マスクコレクション まとめ売り",
    "仮面ライダー マスクコレクション セット",
    "WCF 仮面ライダー セット",
    "WCF 仮面ライダー まとめ売り",
    "一番くじ 仮面ライダー フィギュア セット",
    "一番くじ 仮面ライダー まとめ売り",
    # 盒蛋 / 创绝 / 掌动 / 装动 打包/成套
    "コンバージ 仮面ライダー セット",
    "コンバージ 仮面ライダー まとめ売り",
    "アルティメットソリッド まとめ売り",
    "HDM創絶 まとめ売り",
    "掌動 まとめ売り",
    "装動 まとめ売り",
]

# 黑名单：去除CSM、DX腰带/变身道具、软胶、空盒/说明书/卡片、零件/替换件
COMMON_BLACKLIST = [
    # 去除 CSM 与 DX 声光腰带/道具
    "CSM",
    "csm",
    "コンプリートセレクション",
    "DX",
    "dx",
    "変身ベルト",
    "ドライバー",
    "レイズバックル",
    "ガイアメモリ",
    "オーメダル",
    "ライドウォッチ",
    "プログライズキー",
    "ロックシード",
    "フルボトル",
    "ワンダーライドブック",
    "バイスタンプ",
    "ゴチゾウ",
    "カプセム",
    "ライドケミートレカ",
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
    # 零件 / 替换件 / 配件 / 拆卖（单品强拦，打包货仅拦空盒/说明书/纯零件）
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

# 标题清洗词（只去掉明显状态/平台/卖家废话，保留“仮面ライダー”防止单品查价跑偏）
TITLE_NOISE_WORDS = [
    "新品",
    "未開封",
    "未使用",
    "美品",
    "中古",
    "箱あり",
    "箱無",
    "箱なし",
    "輸送箱",
    "送料無料",
    "送料込み",
    "即購入可",
    "即購入OK",
    "値下げ不可",
    "希少",
    "レア",
    "当時物",
    "正規品",
    "バンダイ",
    "BANDAI",
    "魂ウェブ商店",
    "プレバン",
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
        "交換用",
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


def build_specific_item_query(title):
  """从具体商品标题提炼用于查该单品自身成交价的关键词"""
  q = title
  q = re.sub(r"[【\[（\(][^】\]）\)]*[】\]）\)]", " ", q)
  for noise in TITLE_NOISE_WORDS:
    q = q.replace(noise, " ")
  q = re.sub(r"[^\w\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF\s\-\.]", " ", q)
  tokens = [t.strip() for t in q.split() if len(t.strip()) >= 1]
  return " ".join(tokens[:4]).strip()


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

  for raw in api_items[:35]:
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
    for link_el in links[:35]:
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


def get_specific_item_median(page, item_query, item_cache, lookup_counter):
  """按【单个品】自身的已售成交记录计算中位数价格"""
  now = time.time()
  cached = item_cache.get(item_query)
  if cached and (now - cached["updated_at"] < ITEM_CACHE_HOURS * 3600):
    return cached.get("median_price"), False

  if lookup_counter[0] >= MAX_ITEM_PRICE_LOOKUPS:
    return None, False

  lookup_counter[0] += 1
  print(
      f"🔎 查单品成交中位数 [{lookup_counter[0]}/{MAX_ITEM_PRICE_LOOKUPS}]:"
      f" {item_query}"
  )
  sold_items = scrape_mercari(
      page, item_query, status="sold_out", is_bundle=False
  )
  time.sleep(random.uniform(1.2, 2.2))

  valid_prices = [
      x["price"]
      for x in sold_items
      if 800 <= x["price"] <= SINGLE_MAX_PRICE * 2
  ]
  median_price = (
      int(statistics.median(valid_prices)) if len(valid_prices) >= 2 else None
  )

  item_cache[item_query] = {
      "median_price": median_price,
      "sample_count": len(valid_prices),
      "updated_at": now,
  }
  return median_price, True


def is_time_budget_exceeded(start_ts):
  return (time.time() - start_ts) >= MAX_RUNTIME_SECONDS


def main():
  start_ts = time.time()
  seen_list = load_json(HISTORY_FILE, [])
  seen_items = set(seen_list)
  item_cache = load_json(ITEM_CACHE_FILE, {})

  seen_updated = False
  item_cache_updated = False
  found_deals = []
  total_fetched = 0
  lookup_counter = [0]

  all_single_candidates = []
  seen_batch_ids = set()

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

    # 1. 扫单品在售列表（严格过滤已看商品，绝不重复推送）
    for kw in SINGLE_KEYWORDS:
      if is_time_budget_exceeded(start_ts):
        print("⏱️ 达到安全时间预算，提前进入收尾保存阶段。")
        break

      on_sale_items = scrape_mercari(
          page, kw, status="on_sale", is_bundle=False
      )
      total_fetched += len(on_sale_items)

      for item in on_sale_items:
        if item["id"] in seen_items or item["id"] in seen_batch_ids:
          continue

        seen_items.add(item["id"])
        seen_batch_ids.add(item["id"])
        seen_updated = True

        if SINGLE_MIN_PRICE <= item["price"] <= SINGLE_MAX_PRICE:
          item_query = build_specific_item_query(item["title"])
          if len(item_query) >= 3:
            item["item_query"] = item_query
            all_single_candidates.append(item)

      time.sleep(random.uniform(1.0, 2.0))

    now_ts = time.time()
    uncached_candidates = [
        x
        for x in all_single_candidates
        if not (
            x["item_query"] in item_cache
            and (
                now_ts - item_cache[x["item_query"]]["updated_at"]
                < ITEM_CACHE_HOURS * 3600
            )
        )
    ]
    cached_candidates = [
        x for x in all_single_candidates if x not in uncached_candidates
    ]
    uncached_candidates.sort(key=lambda x: x["price"])
    ordered_candidates = uncached_candidates + cached_candidates

    # 2. 对新上架单品单独查其自身成交中位数并比价
    for item in ordered_candidates:
      if is_time_budget_exceeded(start_ts):
        print("⏱️ 达到安全时间预算，停止新增查价并保存进度。")
        break

      item_query = item["item_query"]
      item_median, updated = get_specific_item_median(
          page, item_query, item_cache, lookup_counter
      )
      if updated:
        item_cache_updated = True

      if not item_median or item_median <= 0:
        continue

      target_price = int(item_median * DISCOUNT_THRESHOLD)
      if item["price"] <= target_price:
        cny_price = round(item["price"] * JPY_TO_CNY, 1)
        est_landed = round(cny_price + SHIPPING_FEE_BUFFER, 1)
        cny_median = round(item_median * JPY_TO_CNY, 1)
        discount = round((item["price"] / item_median) * 10, 1)
        cond_tag = extract_condition_tags(item["title"])

        card_html = (
            "<div"
            " style='border-left:4px solid #ff2442;padding-left:10px;margin-bottom:16px;'>"
            f"<b>🔥【单品 {discount}折】{cond_tag} {item['title']}</b><br>"
            "💰 煤炉价：<b style='color:#ff2442;font-size:16px;'>"
            f"{item['price']} 円</b> (约 ¥{cny_price} | 预估到手约"
            f" <b>¥{est_landed}</b>)<br>🎯 该单品成交中位数：{item_median} 円"
            f" (约 ¥{cny_median}) | 单品词：{item_query}<br>👉 <a"
            f" href='{item['url']}'>复制/打开煤炉链接</a></div>"
        )
        found_deals.append(card_html)

    # 3. 全品类打包/成套退坑扫货（同样严格跳过 seen_items 里的已推商品）
    for kw in BUNDLE_KEYWORDS:
      if is_time_budget_exceeded(start_ts):
        break

      bundle_items = scrape_mercari(
          page, kw, status="on_sale", is_bundle=True
      )
      total_fetched += len(bundle_items)

      for item in bundle_items:
        if item["id"] in seen_items or item["id"] in seen_batch_ids:
          continue

        seen_items.add(item["id"])
        seen_batch_ids.add(item["id"])
        seen_updated = True

        if BUNDLE_MIN_PRICE <= item["price"] <= BUNDLE_MAX_PRICE:
          cny_price = round(item["price"] * JPY_TO_CNY, 1)
          cond_tag = extract_condition_tags(item["title"])

          card_html = (
              "<div"
              " style='border-left:4px solid #1890ff;padding-left:10px;margin-bottom:16px;'>"
              f"<b>📦【成套/打包】{cond_tag} {item['title']}</b><br>"
              "💰 整批价：<b style='color:#1890ff;font-size:16px;'>"
              f"{item['price']} 円</b> (约 <b>¥{cny_price}</b>"
              f" 元，国际运费视箱重另算)<br>🏷️ 词条：{kw}<br>👉 <a"
              f" href='{item['url']}'>点此看主图清点数量</a></div>"
          )
          found_deals.append(card_html)

      time.sleep(random.uniform(1.0, 2.0))

    browser.close()

  print(
      f"📊 本轮扫描统计：共解析在售商品 {total_fetched} 条，新查单品行情"
      f" {lookup_counter[0]} 款，命中全新好价 {len(found_deals)} 条。"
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
          f"🚨假面骑士扫货雷达{page_tag}：新上架 {total_count} 个单品好价/打包！"
      )
      summary_body = (
          "<p>本轮仅推送<b>全新上架</b>且低于<b>单个品自身成交中位数 6.5 折</b>的成品/拼装/合金/雕像/盒蛋及成套打包（已屏蔽CSM与DX腰带道具）：</p><hr>"
          + "".join(batch)
      )
      send_wechat_notify(summary_title, summary_body)
      time.sleep(1)
    print(f"✅ 已分 {total_batches} 条消息推送共 {total_count} 条好价到微信！")
  else:
    print("本轮未发现符合条件的新上架好价。")

  if seen_updated:
    save_json(HISTORY_FILE, list(seen_items)[-5000:])
  if item_cache_updated:
    save_json(ITEM_CACHE_FILE, item_cache)


if __name__ == "__main__":
  main()
