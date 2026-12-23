"""Online SZLCSC / LCEDA API client (no login required)."""

import io
from pathlib import Path
from typing import Union

import requests  # pylint: disable=import-error

LCEDA_SEARCH_API = "https://lceda.cn/api/eda/product/search"
PRO_LCEDA_SEARCH_BY_CODES_API = "https://pro.lceda.cn/api/v2/devices/searchByCodes"
SZLCSC_ATTA_BASE = "https://atta.szlcsc.com"

_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def _is_bitmap(content: bytes) -> bool:
    """Report whether response bytes start with a supported raster image header."""
    return content.startswith(
        (
            b"\x89PNG\r\n\x1a\n",
            b"\xff\xd8\xff",
            b"GIF87a",
            b"GIF89a",
            b"BM",
            b"II*\x00",
            b"MM\x00*",
            b"\x00\x00\x01\x00",
        )
    ) or (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP")


def _is_pdf(content: bytes) -> bool:
    """Report whether response bytes start with a PDF signature."""
    return content.startswith(b"%PDF-")


_SMT_LABEL_MAP = {
    "SMT基础库": "Basic",
    "SMT扩展库": "Extended",
}


def _parse_lceda_stock(item: dict) -> int:
    """Convert LCEDA stockNumber + splitRatio into total piece count."""
    try:
        stock = int(item.get("stockNumber") or 0)
    except (ValueError, TypeError):
        return 0
    try:
        ratio = int(item.get("splitRatio") or 1)
    except (ValueError, TypeError):
        ratio = 1
    return stock * max(1, ratio)


def _extract_lceda_image(raw_image: str) -> str:
    """Extract the first product image URL from LCEDA '<$>' delimited string."""
    if not raw_image:
        return ""
    for part in str(raw_image).split("<$>"):
        url = part.strip()
        if url:
            return url
    return ""


def _extract_lceda_datasheet(pdf_url: str) -> str:
    """Resolve datasheet PDF URL from LCEDA pdfFileUrl field."""
    if not pdf_url:
        return ""
    pdf_url = str(pdf_url)
    if pdf_url.startswith(("http://", "https://")):
        return pdf_url
    if pdf_url.startswith("/"):
        return f"{SZLCSC_ATTA_BASE}{pdf_url}"
    return ""


def extract_szlcsc_cache_fields(vo: dict) -> dict:
    """Extract normalized cache fields (stock, type, description) from productVO."""
    if not isinstance(vo, dict):
        return {"stock": 0, "type": "", "description": ""}
    smt_label = vo.get("smtLabel", "")
    part_type = _SMT_LABEL_MAP.get(smt_label, "")
    if not part_type and smt_label in ("Basic", "Extended"):
        part_type = smt_label
    return {
        "stock": vo.get("stockNumber", 0),
        "type": part_type,
        "description": vo.get("productName", "") or "",
    }


def extract_szlcsc_datasheet(vo: dict) -> str:
    """Extract datasheet PDF URL from a normalized or legacy productVO dict."""
    if not isinstance(vo, dict):
        return ""
    pdf_url = vo.get("pdfUrl") or ""
    if pdf_url:
        return _extract_lceda_datasheet(pdf_url)
    for group in vo.get("fileTypeVOList") or []:
        if not isinstance(group, dict) or group.get("fileType") != "pdf_property":
            continue
        for detail in group.get("detailVOList") or []:
            if not isinstance(detail, dict):
                continue
            file_url = detail.get("fileUrl") or ""
            resolved = _extract_lceda_datasheet(file_url)
            if resolved:
                return resolved
    return ""


def _build_product_vo_from_lceda(item: dict, pro_meta: Union[dict, None] = None) -> dict:
    """Convert an LCEDA search result item (+ optional pro.lceda metadata) to productVO."""
    pro_meta = pro_meta or {}
    part_type = pro_meta.get("type", "")
    if part_type == "Basic":
        smt_label = "SMT基础库"
    elif part_type == "Extended":
        smt_label = "SMT扩展库"
    else:
        smt_label = ""

    prices = []
    for p in item.get("priceList") or []:
        if not isinstance(p, dict):
            continue
        prices.append(
            {
                "spuStartNumber": p.get("startNumber", 1),
                "productPrice": p.get("price"),
            }
        )

    image_url = _extract_lceda_image(item.get("image") or "")
    datasheet = _extract_lceda_datasheet(item.get("pdfFileUrl") or "") or pro_meta.get(
        "datasheet", ""
    )

    return {
        "productId": item.get("id", ""),
        "productCode": item.get("code") or pro_meta.get("lcsc", ""),
        "productModel": item.get("model") or pro_meta.get("mfr_no", ""),
        "productGradePlateName": item.get("brandName") or pro_meta.get("mfr", ""),
        "encapsulationModel": item.get("standard") or pro_meta.get("package", ""),
        "productType": item.get("catalogName", ""),
        "productName": item.get("name") or pro_meta.get("description", ""),
        "stockNumber": _parse_lceda_stock(item),
        "smtLabel": smt_label,
        "productPriceList": prices,
        "bigImageUrl": image_url,
        "pdfUrl": datasheet,
    }


class LCSC_API:
    """Online SZLCSC / LCEDA API client (no login required)."""

    def __init__(self):
        self.headers = {
            "User-Agent": _CHROME_UA,
        }
        self.lceda_headers = {
            "User-Agent": _CHROME_UA,
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": "https://lceda.cn",
            "Referer": "https://lceda.cn/",
        }
        self.pro_lceda_headers = {
            "User-Agent": _CHROME_UA,
            "Content-Type": "application/json",
            "Origin": "https://pro.lceda.cn",
            "Referer": "https://pro.lceda.cn/",
        }

    def get_part_data(self, lcsc_number: str) -> dict:
        """Get data for a given LCSC number from the international JLCPCB API."""
        try:
            r = requests.get(
                f"https://cart.jlcpcb.com/shoppingCart/smtGood/getComponentDetail?componentCode={lcsc_number}",
                headers=self.headers,
                timeout=10,
            )
        except requests.RequestException as e:
            return {"success": False, "msg": f"Request failed: {e}"}
        if r.status_code != requests.codes.ok:  # pylint: disable=no-member
            return {"success": False, "msg": "non-OK HTTP response status"}
        data = r.json()
        if not data.get("data"):
            return {
                "success": False,
                "msg": "returned JSON data does not have expected 'data' attribute",
            }
        return {"success": True, "data": data}

    def fetch_pro_lceda_batch(self, codes: list) -> dict:
        """Batch-lookup part metadata (Basic/Extended class, description, MFR) via pro.lceda.cn.

        Returns a dict mapping uppercase LCSC code -> metadata dict.
        """
        clean_codes = []
        seen = set()
        for c in codes:
            code = str(c or "").strip().upper()
            if code and code not in seen:
                seen.add(code)
                clean_codes.append(code)
        if not clean_codes:
            return {}

        result = {}
        chunk_size = 50
        for start in range(0, len(clean_codes), chunk_size):
            chunk = clean_codes[start : start + chunk_size]
            try:
                r = requests.post(
                    PRO_LCEDA_SEARCH_BY_CODES_API,
                    json={"codes": chunk},
                    headers=self.pro_lceda_headers,
                    timeout=12,
                )
            except requests.RequestException:
                continue
            if r.status_code != requests.codes.ok:  # pylint: disable=no-member
                continue
            try:
                raw = r.json()
            except ValueError:
                continue

            for item in raw.get("result") or []:
                if not isinstance(item, dict):
                    continue
                attrs = item.get("attributes") or {}
                code = str(
                    attrs.get("Supplier Part") or item.get("product_code") or ""
                ).strip().upper()
                if not code:
                    continue
                part_class = str(attrs.get("JLCPCB Part Class") or "")
                part_type = "Basic" if "basic" in part_class.lower() else "Extended"
                result[code] = {
                    "lcsc": code,
                    "type": part_type,
                    "description": attrs.get("LCSC Part Name") or item.get("title") or "",
                    "mfr_no": attrs.get("Manufacturer Part") or "",
                    "mfr": attrs.get("Manufacturer") or "",
                    "package": attrs.get("Supplier Footprint") or "",
                    "datasheet": attrs.get("Datasheet") or "",
                }
        return result

    def _query_lceda_search(self, keyword: str, page: int = 1, page_size: int = 30) -> dict:
        """Execute a POST search against lceda.cn/api/eda/product/search."""
        page_size = max(1, min(page_size, 100))
        payload = {
            "keyword": keyword,
            "currPage": page,
            "pageSize": page_size,
        }
        try:
            r = requests.post(
                LCEDA_SEARCH_API,
                data=payload,
                headers=self.lceda_headers,
                timeout=15,
            )
        except requests.RequestException as e:
            return {"success": False, "msg": f"Request failed: {e}"}

        if r.status_code != requests.codes.ok:  # pylint: disable=no-member
            return {"success": False, "msg": f"non-OK HTTP response: {r.status_code}"}

        try:
            raw = r.json()
        except ValueError:
            return {"success": False, "msg": "Invalid JSON response"}

        if raw.get("code") not in (None, 200) or raw.get("ok") is False:
            return {
                "success": False,
                "msg": f"API error {raw.get('code')}: {raw.get('msg')}",
            }

        search_result = raw.get("result") or {}
        return {
            "success": True,
            "total": search_result.get("total") or 0,
            "items": search_result.get("productList") or [],
        }

    def get_part_data_szlcsc(self, lcsc_number: str) -> dict:
        """Get exact component detail using LCEDA search + pro.lceda.cn metadata (no login)."""
        target_code = lcsc_number.strip().upper()
        if not target_code:
            return {"success": False, "msg": "Empty LCSC part number"}

        res = self._query_lceda_search(target_code, page=1, page_size=10)
        pro_map = self.fetch_pro_lceda_batch([target_code])
        pro_meta = pro_map.get(target_code)

        if res.get("success"):
            for item in res.get("items") or []:
                if str(item.get("code", "")).strip().upper() == target_code:
                    vo = _build_product_vo_from_lceda(item, pro_meta)
                    return {"success": True, "data": {"productVO": vo}}

        # Fallback: if pro.lceda.cn has exact metadata, enrich stock via JLCPCB detail API
        if pro_meta:
            stock = None
            jlc = self.get_part_data(target_code)
            if jlc.get("success"):
                stock = (jlc["data"].get("data") or {}).get("stockCount")
            vo = _build_product_vo_from_lceda({}, pro_meta)
            if stock is not None:
                vo["stockNumber"] = stock
            return {"success": True, "data": {"productVO": vo}}

        if not res.get("success"):
            return res
        return {"success": False, "msg": f"No exact match found for {target_code}"}

    def download_bitmap(self, url: str) -> Union[io.BytesIO, None]:
        """Download a picture of the part and return it only if it is a valid image."""
        headers = self.headers.copy()
        if "szlcsc" in url:
            headers["Referer"] = "https://item.szlcsc.com/"
        try:
            r = requests.get(url, headers=headers, timeout=10)
        except requests.RequestException:
            return None
        if r.status_code != requests.codes.ok or not _is_bitmap(r.content):  # pylint: disable=no-member
            return None
        return io.BytesIO(r.content)

    def download_datasheet(self, url: str, path: Path):
        """Download and save a datasheet PDF from the API."""
        try:
            r = requests.get(url, stream=True, headers=self.headers, timeout=10)
        except requests.RequestException as e:
            return {"success": False, "msg": f"Request failed: {e}"}
        if r.status_code != requests.codes.ok:  # pylint: disable=no-member
            return {"success": False, "msg": "non-OK HTTP response status"}
        content = r.content
        if not content or not _is_pdf(content):
            return {"success": False, "msg": "Downloaded content is not a valid PDF"}
        with open(path, "wb") as f:
            f.write(content)
        return {"success": True, "msg": "Successfully downloaded datasheet!"}

    def search_szlcsc(self, keyword: str, page: int = 1, page_size: int = 30) -> dict:
        """Search SZLCSC via LCEDA product search + batch pro.lceda.cn class enrichment."""
        res = self._query_lceda_search(keyword, page=page, page_size=page_size)
        if not res.get("success"):
            return res

        items = res.get("items") or []
        codes = [item.get("code", "") for item in items if item.get("code")]
        pro_map = self.fetch_pro_lceda_batch(codes)

        results = []
        for item in items:
            code = str(item.get("code") or "").strip().upper()
            pro_meta = pro_map.get(code)
            vo = _build_product_vo_from_lceda(item, pro_meta)
            prices = vo.get("productPriceList") or []
            unit_price = prices[0]["productPrice"] if prices else None
            product_id = vo.get("productId", "")
            url = f"https://item.szlcsc.com/{product_id}.html" if product_id else ""
            cache_fields = extract_szlcsc_cache_fields(vo)

            results.append(
                {
                    "lcsc": vo.get("productCode", ""),
                    "mfr_no": vo.get("productModel", ""),
                    "package": vo.get("encapsulationModel", ""),
                    "stock": cache_fields["stock"],
                    "type": cache_fields["type"],
                    "mfr": vo.get("productGradePlateName", ""),
                    "category": vo.get("productType", ""),
                    "description": cache_fields["description"],
                    "price": unit_price,
                    "url": url,
                    "datasheet": vo.get("pdfUrl", ""),
                    "image_url": vo.get("bigImageUrl", ""),
                    "joints": 0,
                }
            )

        return {"success": True, "total": res.get("total", 0), "results": results}
