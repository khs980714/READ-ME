"""외부 도서 사이트 스크래핑 — 검색(후보 수집) · 상세 페이지 · URL 기반 수집 · 통합 수집.

수집 값: 썸네일, 소개, 저자, 출판사, 목차 (Naver API는 쓰지 않음)
"""

import logging
import re
import time
import urllib.parse
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from django.conf import settings

logger = logging.getLogger(__name__)


def _normalize_title(title: str) -> str:
    """검색용 제목 정규화 — '(개정판)', '(2판)' 등 판형 표현 제거."""
    normalized = re.sub(
        r"[\(\[（［][^\)\]）］]*?(개정|증보|완전|전면|개편|판|edition)[^\)\]）］]*?[\)\]）］]",
        "", title, flags=re.IGNORECASE,
    )
    return normalized.strip()


def _split_description_toc(text: str) -> tuple[str, str]:
    """설명 텍스트에서 목차 섹션 분리.

    '목차', '차례' 등 섹션 헤더를 기준으로 설명 / 목차로 분리합니다.
    반환: (description, toc) — toc가 없으면 빈 문자열.
    """
    if not text:
        return text, ""

    _TOC_MARKERS = [
        r"(?:^|\n)\s*(?:■\s*|◎\s*|▶\s*|【\s*)?목\s*차(?:\s*】)?\s*(?:\n|$)",
        r"(?:^|\n)\s*차\s*례\s*(?:\n|$)",
        r"(?:^|\n)\s*\[\s*목\s*차\s*\]\s*(?:\n|$)",
        r"(?:^|\n)\s*<\s*목\s*차\s*>\s*(?:\n|$)",
    ]

    for pattern in _TOC_MARKERS:
        m = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
        if m:
            desc_part = text[: m.start()].strip()
            toc_part = text[m.start() :].strip()
            if desc_part and len(toc_part) > 20:
                return desc_part[:2000], toc_part[:8000]

    return text, ""

# ── 수집 대상 사이트 (도메인은 코드가 아니라 .env BOOK_SCRAP_DOMAIN) ──
# 사이트 구조: search.<도메인>(검색) · product.<도메인>(상세·목차 API) · ebook-product.<도메인>(전자책, 제외)


class ScrapNotConfigured(RuntimeError):
    """BOOK_SCRAP_DOMAIN이 비어 있음."""


def _domain() -> str:
    domain = (getattr(settings, "BOOK_SCRAP_DOMAIN", "") or "").strip().lower()
    if not domain:
        raise ScrapNotConfigured("BOOK_SCRAP_DOMAIN이 설정되지 않아 도서 정보를 수집할 수 없습니다.")
    return domain


def _host(sub: str) -> str:
    return f"{sub}.{_domain()}"


def is_scrap_detail_url(url: str) -> bool:
    """수집 대상 사이트의 상세 페이지 링크인지 — 호스트가 정확히 product.<도메인>이고 https/http일 때만.

    (부분 문자열 비교를 쓰면 "product.<도메인>.attacker.com" 같은 주소로 서버가 임의 요청을 보내게 됨)
    """
    try:
        parsed = urlparse((url or "").strip())
        return parsed.scheme in ("https", "http") and (parsed.hostname or "").lower() == _host("product")
    except (ValueError, ScrapNotConfigured):
        return False


def _headers() -> dict:
    # 상세 페이지는 CloudFront 뒤에 있어 Referer/Accept 헤더가 없으면
    # User-Agent가 정상이어도 빈 응답(200, Content-Length 0)을 반환한다.
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9",
        "Referer": f"https://{_host('www')}/",
    }


def fetch_scrap_book_info(title: str) -> dict | None:
    """외부 도서 사이트 검색 결과 중 첫 번째 후보의 상세 정보를 스크래핑."""
    candidates = fetch_scrap_candidates(title, max_results=1)
    if not candidates:
        return None
    time.sleep(0.5)
    return fetch_scrap_book_detail(candidates[0]["href"])


def fetch_scrap_book_detail(href: str) -> dict | None:
    """외부 도서 사이트 상세 페이지 링크(product.<도메인>/detail/...)에서 도서 정보 수집.

    수집 항목: 썸네일, 도서명, 부제, 판차, 저자, 출판사, 출판 연도, 설명, 목차.
    목차는 도서에 따라 외부 도서 사이트에 데이터가 없을 수 있어 없으면 생략한다.
    """
    if not is_scrap_detail_url(href):   # 요청으로 받은 링크도 거치므로 수집 대상 사이트만 허용
        logger.warning("수집 대상이 아닌 링크 거부: %s", (href or "")[:200])
        return None
    try:
        resp = requests.get(href, headers=_headers(), timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        result: dict = {}

        # 도서명 — 상단 타이틀 영역의 <h1>
        # (#bookSimpleIntro 는 책소개 첫 줄이므로 도서명/부제로 쓰지 않는다)
        title_tag = soup.select_one("h1") or soup.select_one(".prod_title")
        if title_tag:
            title_text = title_tag.get_text(" ", strip=True)
            if title_text:
                result["title"] = title_text
        if not result.get("title"):
            og_alt = soup.select_one('meta[property="og:image:alt"]')
            if og_alt and og_alt.get("content", "").strip():
                result["title"] = og_alt["content"].strip()

        # 부제·판차 — <h1> 바로 다음 형제 <p>
        #   span.font-medium      → 부제
        #   span.text-gray-800 (그 외) → 판차 정보 ("2 판" 등)
        if title_tag and title_tag.name == "h1":
            subtitle_p = title_tag.find_next_sibling("p")
            if subtitle_p:
                subtitle_parts, edition_parts = [], []
                for span in subtitle_p.select("span.text-gray-800"):
                    text = span.get_text(" ", strip=True)
                    if not text:
                        continue
                    if "font-medium" in span.get("class", []):
                        subtitle_parts.append(text)
                    else:
                        edition_parts.append(text)
                if subtitle_parts:
                    result["subtitle"] = " ".join(subtitle_parts)
                if edition_parts:
                    # "2 판" → "2판" (기존 데이터 형식에 맞춤)
                    edition = re.sub(r"(\d)\s+(판|권|편)", r"\1\2", " ".join(edition_parts))
                    result["edition"] = edition

        # 저자/역자 — 여러 명인 경우 쉼표로 연결
        author_info = soup.select_one("#author-info")
        if author_info:
            authors = [a.get_text(strip=True) for a in author_info.select("a")]
            if authors:
                result["author"] = ", ".join(authors)

        # 출판사 + 출판 연도
        publisher_info = soup.select_one("#publisher-info")
        if publisher_info:
            pub_link = publisher_info.select_one("a")
            if pub_link:
                result["publisher"] = pub_link.get_text(strip=True)
            year_match = re.search(r"(\d{4})년", publisher_info.get_text())
            if year_match:
                result["publication_year"] = int(year_match.group(1))

        # 썸네일
        thumb_tag = soup.select_one('img[alt$="대표 이미지"]')
        if thumb_tag and thumb_tag.get("src"):
            result["thumbnail_url"] = thumb_tag["src"]

        # 도서 소개
        intro_tag = soup.select_one("#bookDescription")
        if not intro_tag:
            intro_tag = soup.select_one(".intro_bottom") or soup.select_one("[data-tab-cont='introduce']")
        if intro_tag:
            text = intro_tag.get_text(separator="\n", strip=True)
            if text:
                result["description"] = text[:2000]

        # 목차 — 상세 페이지 HTML에는 스켈레톤만 내려오고(클라이언트에서 뷰포트에
        # 들어올 때 렌더링), 실제 텍스트는 내부 컴포넌트 API에서 별도로 받아온다.
        item_id = href.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        if item_id:
            try:
                comp_resp = requests.get(
                    f"https://{_host('product')}/api/gw/pdt/v2/product/component/{item_id}/middle",
                    headers=_headers(), timeout=10,
                )
                comp_resp.raise_for_status()
                toc_text = comp_resp.json().get("data", {}).get("middle", {}).get("contentTableList")
                if toc_text:
                    result["toc"] = toc_text.strip()
            except Exception as exc:
                logger.warning("외부 도서 사이트 목차 API 수집 실패 (%s): %s", item_id, exc)

        return result if result else None
    except Exception as exc:
        logger.warning("외부 도서 사이트 상세 수집 실패 (%s): %s", href, exc)
        return None


def fetch_scrap_candidates(title: str, max_results: int = 10) -> list[dict]:
    """외부 도서 사이트 검색 결과에서 후보 도서 목록 수집.

    수집 항목: 도서명, 링크(href), 저자(subtitle에 담음), 판차 정보(edition_info)
    전자책(ebook-product.<도메인>)은 제외하고 종이책만 대상으로 한다.

    검색 결과는 `.prod_item` 중 추천 캐러셀(`.swiper-container`) 하위가 아닌
    항목만 유효하다 — 캐러셀 쪽 `.prod_item`은 실제 검색 결과가 아니다.
    """
    try:
        search_url = (
            f"https://{_host('search')}/search"
            f"?keyword={urllib.parse.quote(_normalize_title(title))}"
        )
        resp = requests.get(search_url, headers=_headers(), timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        candidates = []
        for item in soup.select(".prod_item"):
            if item.find_parent(class_="swiper-container"):
                continue

            link_tag = item.select_one("a.prod_link[href]") or item.select_one('a[href*="/detail/"]')
            if not link_tag:
                continue
            href = link_tag.get("href", "")
            if not is_scrap_detail_url(href):
                continue

            name_tag = item.select_one(".prod_name_group a.prod_info")
            if not name_tag:
                continue
            category_tag = name_tag.select_one(".prod_category")
            if category_tag:
                category_tag.extract()
            title_text = name_tag.get_text(strip=True)
            if not title_text:
                continue

            author_tag = item.select_one(".prod_author_info a.author")
            edition_tag = item.select_one(".prod_desc_info .prod_desc.normal")

            candidates.append({
                "title":        title_text,
                "href":         href,
                "subtitle":     author_tag.get_text(strip=True) if author_tag else "",
                "edition_info": edition_tag.get_text(strip=True) if edition_tag else "",
            })
            if len(candidates) >= max_results:
                break

        return candidates
    except Exception as exc:
        logger.warning("수집 후보 수집 실패 (%s): %s", title, exc)
        return []


def clean_toc_artifacts(text: str) -> str:
    """목차 텍스트에서 스크래핑 시 남는 UI 잔여 문자(접어보기 등)를 제거하고 정리합니다."""
    text = re.sub(r'(?m)^\s*(미리보기|펼쳐보기|접기|접어보기)\s*$', '', text)
    text = re.sub(r'\s*(접어보기)\s*', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def scrape_from_url(url: str) -> dict:
    """링크를 분석해 소스를 판별하고 도서 정보를 수집합니다.

    반환 형태:
        {"status": "ok",          "data": {...}}   — 수집 성공
        {"status": "unsupported"}                   — 미지원 소스
        {"status": "error",       "message": str}  — 수집 실패
    """
    if is_scrap_detail_url(url):
        data = fetch_scrap_book_detail(url)
        if data:
            return {"status": "ok", "data": data}
        return {"status": "error", "message": "외부 도서 사이트 페이지에서 데이터를 가져오지 못했습니다."}

    return {"status": "unsupported"}


def fetch_book_info(
    title: str, author: str = "", return_candidates: bool = False
) -> dict | tuple[dict, list[dict]]:
    """외부 도서 사이트에서 도서 정보 수집.

    description에 목차 섹션이 포함된 경우 자동으로 분리합니다.
    return_candidates=True이면 (collected, candidates) 튜플 반환.
    """
    collected: dict = {"thumbnail_url": "", "description": "", "toc": ""}

    candidates = fetch_scrap_candidates(title)
    if candidates:
        info = fetch_scrap_book_detail(candidates[0]["href"])
        if info:
            if info.get("thumbnail_url"):
                collected["thumbnail_url"] = info["thumbnail_url"]
            if info.get("description"):
                desc, toc_from_desc = _split_description_toc(info["description"])
                collected["description"] = desc
                if toc_from_desc:
                    collected["toc"] = toc_from_desc
            if info.get("toc") and not collected["toc"]:
                collected["toc"] = info["toc"]

    if return_candidates:
        return collected, candidates
    return collected
