import os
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
SHIPPING_FEE_BUFFER = 35    # 单件预估国际运费+手续费（人民币元，供算毛利参考）
DISCOUNT_THRESHOLD = 0.72   # 单品低于市场均价的折扣线（0.72 = 7.2折）
CACHE_EXPIRE_HOURS = 8      # 市场均价缓存有效期（小时）

HISTORY_FILE = "seen_items.json"
CACHE_FILE = "price_cache.json"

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
    "装動 仮面ライダー"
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
    "ゴチゾウ まとめ売り"
]
BUNDLE_MIN_PRICE = 2500     # 打包货最低价（日元）
BUNDLE_MAX_PRICE = 50000    # 打包货最高拿货预算（日元）

# 排除软胶及纯空盒、纯纸片/卡片/海报（保留零件与微瑕/战损）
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
    card_text = (item.inner_text() or "").strip() if item else ""

    # 1. 多重策略提取价格
    price = 0
    if item:
                for selector in ['[data-testid="price"]', 'span[class*="number"]', 'span[class*="price"]']:

