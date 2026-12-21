#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline GPS -> bilingual place names for TimeEcho.

Ported from D:/auto-album/geocoder.py so the two projects use the same
rules: GeoNames cities15000 + admin1 + countryInfo, 2-degree index cells,
15 km same-city priority, 200 km hard limit, and manual box overrides /
aliases from geo_data/location_rules.json.

Adds a Chinese display layer on top of the original lowercase English
``cc.province.city`` key, using GeoNames alternate names plus a small
curated map for the cities actually present in this album.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
GEO_DATA_DIR = APP_DIR / "geo_data"
CITIES_FILE = GEO_DATA_DIR / "cities15000.txt"
ADMIN1_FILE = GEO_DATA_DIR / "admin1CodesASCII.txt"
COUNTRY_FILE = GEO_DATA_DIR / "countryInfo.txt"
LOCATION_RULES_FILE = GEO_DATA_DIR / "location_rules.json"

CELL_SIZE = 2.0
RINGS = (0, 1, 2)
SAME_CITY_RADIUS_KM = 15.0
MAX_GEO_DISTANCE_KM = 200.0
CITY_FEATURE_CODES = {"PPL", "PPLA", "PPLA2", "PPLC", "PPLG"}

CJK_RE = re.compile(r"[\u3400-\u9fff]")
KANA_RE = re.compile(r"[\u3040-\u30ff]")
TRAD_CHARS = set("臺灣倫廣東寶萬錦亞國際機場學醫漢語體實現發匯導龍馬鳥風雲車長門問題關實華強環邊區縣鎮蘇寧遼寧陝西貴州雲南")

COUNTRY_ZH = {
    "cn": "中国", "hk": "中国香港", "tw": "中国台湾", "mo": "中国澳门",
    "ca": "加拿大", "us": "美国", "cu": "古巴", "th": "泰国", "mm": "缅甸",
    "id": "印度尼西亚", "kz": "哈萨克斯坦", "jp": "日本", "ph": "菲律宾",
    "gb": "英国", "fr": "法国", "de": "德国", "it": "意大利", "es": "西班牙",
    "au": "澳大利亚", "nz": "新西兰", "kr": "韩国", "sg": "新加坡",
    "my": "马来西亚", "vn": "越南", "in": "印度", "ru": "俄罗斯",
}
COUNTRY_EN_OVERRIDE = {
    "hk": "Hong Kong, China",
    "tw": "Taiwan, China",
    "mo": "Macao, China",
}
PROVINCE_ZH = {
    ("cn", "anhui"): "安徽", ("cn", "beijing"): "北京", ("cn", "chongqing"): "重庆",
    ("cn", "gansu"): "甘肃", ("cn", "guangdong"): "广东", ("cn", "guangxi"): "广西",
    ("cn", "guizhou"): "贵州", ("cn", "henan"): "河南", ("cn", "hubei"): "湖北",
    ("cn", "hunan"): "湖南", ("cn", "jiangsu"): "江苏", ("cn", "jiangxi"): "江西",
    ("cn", "liaoning"): "辽宁", ("cn", "shaanxi"): "陕西", ("cn", "shanghai"): "上海",
    ("cn", "sichuan"): "四川", ("cn", "xinjiang"): "新疆", ("cn", "yunnan"): "云南",
    ("cn", "zhejiang"): "浙江", ("cn", "tianjin"): "天津", ("cn", "hebei"): "河北",
    ("cn", "shanxi"): "山西", ("cn", "jilin"): "吉林", ("cn", "heilongjiang"): "黑龙江",
    ("cn", "fujian"): "福建", ("cn", "hainan"): "海南", ("cn", "qinghai"): "青海",
    ("cn", "ningxia"): "宁夏", ("cn", "tibet"): "西藏", ("cn", "inner mongolia"): "内蒙古",
    ("ca", "ontario"): "安大略", ("ca", "quebec"): "魁北克", ("ca", "british columbia"): "不列颠哥伦比亚",
    ("ca", "alberta"): "艾伯塔", ("ca", "manitoba"): "曼尼托巴", ("ca", "saskatchewan"): "萨斯喀彻温",
    ("ca", "nova scotia"): "新斯科舍", ("ca", "new brunswick"): "新不伦瑞克",
    ("ca", "prince edward island"): "爱德华王子岛", ("ca", "newfoundland and labrador"): "纽芬兰与拉布拉多",
    ("ca", "yukon"): "育空", ("ca", "northwest territories"): "西北地区", ("ca", "nunavut"): "努纳武特",
    ("us", "california"): "加利福尼亚", ("us", "new york"): "纽约州", ("us", "michigan"): "密歇根",
    ("us", "illinois"): "伊利诺伊", ("us", "washington"): "华盛顿州", ("us", "texas"): "得克萨斯",
    ("us", "florida"): "佛罗里达", ("us", "georgia"): "佐治亚", ("us", "pennsylvania"): "宾夕法尼亚",
    ("cu", "havana"): "哈瓦那", ("cu", "matanzas province"): "马坦萨斯", ("cu", "mayabeque"): "马亚韦克",
    ("hk", "hong kong"): "香港", ("hk", "central and western"): "中西区", ("hk", "islands"): "离岛",
    ("hk", "sai kung district"): "西贡", ("hk", "sha tin"): "沙田", ("hk", "tai po"): "大埔",
    ("hk", "tuen mun"): "屯门", ("tw", "taiwan"): "台湾",
    ("th", "bangkok"): "曼谷", ("th", "krabi"): "甲米", ("th", "phuket"): "普吉",
    ("id", "bali"): "巴厘岛", ("id", "west nusa tenggara"): "西努沙登加拉",
    ("jp", "kagoshima"): "鹿儿岛", ("kz", "karaganda"): "卡拉干达", ("kz", "zhetysu region"): "哲提苏州",
    ("mm", "shan state"): "掸邦", ("ph", "central visayas"): "中米沙鄢",
}
CITY_ZH = {
    "cn.guangdong.shenzhen": "深圳", "cn.guangdong.guangzhou": "广州",
    "cn.sichuan.chengdu": "成都", "cn.shanghai.shanghai": "上海",
    "cn.beijing.beijing": "北京", "cn.zhejiang.hangzhou": "杭州",
    "cn.shaanxi.xi'an": "西安", "cn.liaoning.dalian": "大连",
    "cn.yunnan.kunming": "昆明", "cn.yunnan.yongning": "永宁",
    "cn.xinjiang.huyanghe": "胡杨河", "cn.xinjiang.ghulja": "伊宁",
    "cn.xinjiang.jelilyuezi": "精河", "ca.ontario.markham": "万锦市",
    "ca.ontario.toronto": "多伦多", "ca.ontario.ottawa": "渥太华",
    "ca.ontario.vaughan": "旺市", "ca.quebec.montreal": "蒙特利尔",
    "ca.quebec.quebec": "魁北克市", "ca.british columbia.vancouver": "温哥华",
    "ca.prince edward island.charlottetown": "夏洛特敦",
    "ca.new brunswick.new brunswick": "新不伦瑞克",
    "us.new york.new york city": "纽约", "us.california.los angeles": "洛杉矶",
    "us.california.seaside": "锡赛德", "us.michigan.detroit": "底特律",
    "cu.havana.havana": "哈瓦那", "cu.matanzas province.varadero": "巴拉德罗",
    "th.krabi.krabi": "甲米", "th.bangkok.bangkok": "曼谷", "th.phuket.phuket": "普吉",
    "hk.hong kong.hong kong": "香港", "hk.central and western.central": "中环",
    "tw.taiwan.taipei": "台北",
    "ph.central visayas.tagbilaran city": "塔比拉兰", "ca.ontario.owen sound": "欧文桑德",
    "ca.nova scotia.glace bay": "格拉斯湾", "ca.ontario.east gwillimbury": "东贵林伯里",
    "ca.quebec.neufchatel-est-lebourgneuf": "勒布尔纳夫-东纳沙泰尔", "cn.yunnan.qushi": "曲石",
    "ca.ontario.bracebridge": "布雷斯布里奇", "ca.ontario.collingwood": "科林伍德",
    "ca.quebec.rimouski": "里穆斯基", "mm.shan state.mu-se": "木姐",
    "ca.nova scotia.new glasgow": "新格拉斯哥", "ca.new brunswick.miramichi": "米拉米希",
    "ca.ontario.clarence-rockland": "克拉伦斯-罗克兰", "ca.nova scotia.halifax": "哈利法克斯",
    "ca.ontario.orangeville": "奥兰治维尔", "ca.quebec.sept-iles": "七岛",
    "ca.ontario.innisfil": "因尼斯菲尔", "id.west nusa tenggara.selong": "瑟龙",
    "cn.sichuan.jiangyou": "江油", "ca.quebec.saint-jerome": "圣热罗姆",
    "cn.yunnan.gudong": "固东", "us.illinois.arlington heights": "阿灵顿高地",
}


def clean_name(raw: str) -> str:
    text = raw.split(",")[0]
    text = re.sub(r"\s*\([^)]*\)", "", text)
    text = re.sub(r"[^A-Za-z0-9 .'-]", "", text)
    text = text.replace(".", "")
    text = re.sub(r"\s+", " ", text).strip(" '-")
    return text


def pick_chinese(ascii_name: str, alt_names: str, key: str = "") -> str:
    if key in CITY_ZH:
        return CITY_ZH[key]
    candidates = []
    for raw in (alt_names or "").split(","):
        name = raw.strip()
        han = "".join(CJK_RE.findall(name))
        if not han or KANA_RE.search(name) or not (2 <= len(han) <= 8):
            continue
        candidates.append(name)
    if not candidates:
        return ""

    def score(name: str) -> tuple[int, int]:
        s = 0
        if any(ch in TRAD_CHARS for ch in name):
            s -= 10
        han_len = len("".join(CJK_RE.findall(name)))
        s -= max(0, han_len - 4) * 2
        if name.endswith(("市", "省", "县", "区")):
            s -= 1
        return (-s, len(name))

    return sorted(candidates, key=score)[0]


@dataclass
class City:
    name: str
    province: str
    country: str
    lat: float
    lon: float
    population: int = 0
    zh: str = ""
    location_key: str = ""

    @property
    def location(self) -> str:
        return self.location_key or f"{self.country}.{self.province.lower()}.{self.name.lower()}"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    value = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(value)))


class GeoNames:
    def __init__(self) -> None:
        self.cities: list[City] = []
        self.index: dict[tuple[int, int], list[int]] = {}
        self.city_by_key: dict[str, City] = {}
        self.admin1: dict[str, str] = {}
        self.countries: dict[str, str] = {}
        self.city_cache: dict[tuple[float, float], City | None] = {}
        self.key_cache: dict[tuple[float, float], str | None] = {}
        self.overrides: list[tuple[float, float, float, float, str]] = []
        self.aliases: dict[str, str] = {}
        self.legacy = False

    @classmethod
    def load(cls, rules: bool = True, legacy: bool = False) -> "GeoNames":
        for path in (CITIES_FILE, ADMIN1_FILE, COUNTRY_FILE):
            if not path.is_file():
                raise FileNotFoundError(f"Missing GeoNames data: {path}")
        inst = cls()
        inst.legacy = legacy
        inst.admin1 = inst._load_admin1()
        inst.countries = inst._load_countries()
        if rules and not legacy:
            inst._load_rules()
        with CITIES_FILE.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 11:
                    continue
                try:
                    lat, lon = float(parts[4]), float(parts[5])
                except ValueError:
                    continue
                ascii_name = clean_name(parts[2] or parts[1])
                if not ascii_name or parts[7] not in CITY_FEATURE_CODES:
                    continue
                country = parts[8].lower()
                province = clean_name(inst.admin1.get(f"{parts[8]}.{parts[10]}", "")) or inst.countries.get(parts[8], country)
                try:
                    population = int(parts[14] or 0)
                except (ValueError, IndexError):
                    population = 0
                key = f"{country}.{province.lower()}.{ascii_name.lower()}"
                city = City(
                    name=ascii_name, province=province, country=country,
                    lat=lat, lon=lon, population=population,
                    zh=pick_chinese(ascii_name, parts[3] if len(parts) > 3 else "", key),
                    location_key=key,
                )
                city_id = len(inst.cities)
                inst.cities.append(city)
                inst.index.setdefault(inst._cell(lat, lon), []).append(city_id)
                old = inst.city_by_key.get(key)
                if old is None or population > old.population:
                    inst.city_by_key[key] = city
        return inst

    def _load_rules(self) -> None:
        if not LOCATION_RULES_FILE.is_file():
            return
        data = json.loads(LOCATION_RULES_FILE.read_text(encoding="utf-8"))
        for entry in data.get("overrides", []):
            box, location = entry.get("box"), entry.get("location")
            if isinstance(box, list) and len(box) == 4 and isinstance(location, str):
                lat_min, lat_max, lon_min, lon_max = (float(v) for v in box)
                self.overrides.append((lat_min, lat_max, lon_min, lon_max, location.lower()))
        for source, target in (data.get("aliases") or {}).items():
            if isinstance(source, str) and isinstance(target, str):
                self.aliases[source.lower()] = target.lower()

    @staticmethod
    def _load_admin1() -> dict[str, str]:
        result: dict[str, str] = {}
        with ADMIN1_FILE.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2 and parts[0]:
                    result[parts[0]] = parts[1]
        return result

    @staticmethod
    def _load_countries() -> dict[str, str]:
        result: dict[str, str] = {}
        with COUNTRY_FILE.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line or line.startswith("#"):
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 5:
                    result[parts[0]] = parts[4]
        return result

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return int(math.floor(lat / CELL_SIZE)), int(math.floor(lon / CELL_SIZE))

    def reverse(self, lat: float, lon: float) -> str | None:
        if not (math.isfinite(lat) and math.isfinite(lon)):
            return None
        key = (round(lat, 3), round(lon, 3))
        if key not in self.key_cache:
            self.key_cache[key] = self._location_uncached(lat, lon)
        return self.key_cache[key]

    def _location_uncached(self, lat: float, lon: float) -> str | None:
        for lat_min, lat_max, lon_min, lon_max, location in self.overrides:
            if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
                return location
        city = self._city(lat, lon)
        if city is None:
            return None
        return self.aliases.get(city.location, city.location)

    def _city(self, lat: float, lon: float) -> City | None:
        key = (round(lat, 3), round(lon, 3))
        if key not in self.city_cache:
            self.city_cache[key] = self._reverse_uncached(lat, lon)
        return self.city_cache[key]

    def _reverse_uncached(self, lat: float, lon: float) -> City | None:
        base_lat, base_lon = self._cell(lat, lon)
        candidates: list[tuple[float, City]] = []
        for ring in RINGS:
            for dx in range(-ring, ring + 1):
                for dy in range(-ring, ring + 1):
                    if ring and max(abs(dx), abs(dy)) != ring:
                        continue
                    for city_id in self.index.get((base_lat + dx, base_lon + dy), ()):
                        city = self.cities[city_id]
                        candidates.append((haversine_km(lat, lon, city.lat, city.lon), city))
        if not candidates:
            return None
        if self.legacy:
            nearby = [x for x in candidates if x[0] <= SAME_CITY_RADIUS_KM]
            chosen = max(nearby, key=lambda x: (x[1].population, -x[0])) if nearby else min(candidates, key=lambda x: x[0])
            return chosen[1] if chosen[0] <= MAX_GEO_DISTANCE_KM else None
        nearest = min(candidates, key=lambda x: (x[0], -x[1].population))
        if nearest[0] > MAX_GEO_DISTANCE_KM:
            return None
        nearby = [
            x for x in candidates
            if x[0] <= SAME_CITY_RADIUS_KM and x[1].country == nearest[1].country
        ]
        chosen = max(nearby, key=lambda x: (x[1].population, -x[0])) if nearby else nearest
        return chosen[1]

    @staticmethod
    def _dedupe(parts: list[str]) -> str:
        seen: list[str] = []
        for item in parts:
            if item and item not in seen:
                seen.append(item)
        return " · ".join(seen)

    def describe(self, key: str) -> dict:
        parts = key.split(".")
        country = parts[0] if parts else ""
        province = parts[1] if len(parts) > 1 else ""
        city_part = parts[2] if len(parts) > 2 else province
        city = self.city_by_key.get(key)
        city_en = city.name if city else city_part.replace("+", " ").title()
        city_zh = (city.zh if city else "") or CITY_ZH.get(key, "")
        province_en = self.admin1.get(f"{country.upper()}.{province}", "") or province.replace("+", " ").title()
        province_zh = PROVINCE_ZH.get((country, province), "")
        country_en = COUNTRY_EN_OVERRIDE.get(country) or self.countries.get(country.upper(), country.upper())
        country_zh = COUNTRY_ZH.get(country, country.upper())
        zh_full = self._dedupe([country_zh, province_zh, city_zh or city_en])
        en_full = ", ".join(self._dedupe([city_en, province_en, country_en]).split(" · "))
        return {
            "key": key,
            "zh": city_zh or city_en,
            "en": city_en,
            "zh_full": zh_full,
            "en_full": en_full,
            "country": country,
            "country_zh": country_zh,
            "country_en": country_en,
            "province_zh": province_zh,
            "province_en": province_en,
            "source": "geonames+rules",
        }

    def resolve(self, lat: float, lon: float) -> dict | None:
        key = self.reverse(lat, lon)
        if not key:
            return None
        info = self.describe(key)
        info["lat"] = round(lat, 6)
        info["lon"] = round(lon, 6)
        return info
